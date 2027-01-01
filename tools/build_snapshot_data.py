#!/usr/bin/env python3
"""Build samples/regional-snapshot/data/oklahoma.json from free public sources.

Sources (no paid data, no API keys needed):
  - U.S. Census Bureau, American Community Survey 5-year data profiles (api.census.gov)
  - U.S. BLS Local Area Unemployment Statistics, produced with the Oklahoma
    Employment Security Commission (api.bls.gov, public v1 endpoint)
  - U.S. BLS Quarterly Census of Employment and Wages open data (data.bls.gov/cew)

Optional env vars: CENSUS_KEY, BLS_KEY (free keys raise the daily limits).
Runs on the Python standard library only.
"""
import csv, io, json, os, sys, time, datetime, urllib.request, urllib.parse

STATE = "40"
OUT = sys.argv[1] if len(sys.argv) > 1 else "samples/regional-snapshot/data/oklahoma.json"
UA = {"User-Agent": "northstar-regional-snapshot/1.0 (data build script)"}
METROS = {  # CBSA code: short name
    "46140": "Tulsa metro", "36420": "Oklahoma City metro",
    "30020": "Lawton metro", "21420": "Enid metro",
}
log = []

def get(url, data=None, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=dict(UA, **({"Content-Type": "application/json"} if data else {})))
            with urllib.request.urlopen(req, timeout=90) as r:
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa
            err = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"{url}: {err}")

def num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f <= -1e8:  # Census uses -666666666 etc. for missing
        return None
    return int(f) if f.is_integer() else f

# ---------------- ACS 5-year profile ----------------
WANT = {  # key: (table prefix, label ends with)
    "population": ("DP05", "Estimate!!SEX AND AGE!!Total population"),
    "median_age": ("DP05", "Estimate!!SEX AND AGE!!Total population!!Median age (years)"),
    "median_household_income": ("DP03", "!!Total households!!Median household income (dollars)"),
    "poverty_pct": ("DP03", "Percent!!PERCENTAGE OF FAMILIES AND PEOPLE WHOSE INCOME IN THE PAST 12 MONTHS IS BELOW THE POVERTY LEVEL!!All people"),
    "lfpr_pct": ("DP03", "Percent!!EMPLOYMENT STATUS!!Population 16 years and over!!In labor force"),
    "commute_min": ("DP03", "Estimate!!COMMUTING TO WORK!!Workers 16 years and over!!Mean travel time to work (minutes)"),
    "uninsured_pct": ("DP03", "!!Civilian noninstitutionalized population!!No health insurance coverage"),
    "hs_plus_pct": ("DP02", "Percent!!EDUCATIONAL ATTAINMENT!!Population 25 years and over!!High school graduate or higher"),
    "ba_plus_pct": ("DP02", "Percent!!EDUCATIONAL ATTAINMENT!!Population 25 years and over!!Bachelor's degree or higher"),
    "broadband_pct": ("DP02", "Percent!!COMPUTERS AND INTERNET USE!!Total households!!With a broadband Internet subscription"),
}

def census(url):
    key = os.environ.get("CENSUS_KEY")
    if key:
        url += "&key=" + key
    t = get(url)
    try:
        rows = json.loads(t)
    except ValueError:
        raise RuntimeError("Census said: " + " ".join(t.split())[:300] + " | url: " + url.split("?")[1][:250])
    head = rows[0]
    return [dict(zip(head, r)) for r in rows[1:]]

def acs_year():
    this = datetime.date.today().year
    for y in range(this - 1, this - 6, -1):
        try:
            json.loads(get(f"https://api.census.gov/data/{y}/acs/acs5/profile/variables/DP05_0001E.json", tries=1))
            return y
        except Exception:
            continue
    raise RuntimeError("No ACS 5-year profile found")

def acs_vars(y):
    v = json.loads(get(f"https://api.census.gov/data/{y}/acs/acs5/profile/variables.json"))["variables"]
    codes = {}
    for k, (pre, lab) in WANT.items():
        hits = [c for c, d in v.items() if c.startswith(pre) and (c.endswith("E") or c.endswith("PE"))
                and d.get("label", "").replace("'", "'").endswith(lab)]
        if k == "population":
            hits = [c for c in hits if v[c]["label"] == lab]
        hits.sort()
        if hits:
            codes[k] = hits[0]
        else:
            log.append(f"ACS {y}: no variable for {k}")
    return codes

def acs_pull(y, codes):
    get_ = ",".join(["NAME"] + list(codes.values()))
    base = f"https://api.census.gov/data/{y}/acs/acs5/profile?get={get_}"
    geos = {
        "county": census(base + f"&for=county:*&in=state:{STATE}"),
        "state": census(base + f"&for=state:{STATE}"),
    }
    try:
        geos["metro"] = census(base + "&for=" + urllib.parse.quote("metropolitan statistical area/micropolitan statistical area") + ":" + ",".join(METROS))
    except Exception as e:
        log.append(f"ACS metros: {e}")
        print("::warning::ACS metros: " + str(e)[:800])
    out = {}
    for kind, rows in geos.items():
        for r in rows:
            if kind == "county":
                gid = "c" + r["county"]
            elif kind == "state":
                gid = "state"
            else:
                gid = "m" + r["metropolitan statistical area/micropolitan statistical area"]
            out[gid] = {"name": r["NAME"], **{k: num(r.get(c)) for k, c in codes.items()}}
    return out

# ---------------- LAUS (BLS with OESC) ----------------
def laus_area(gid):
    if gid == "state":
        return f"ST{STATE}00000000000"
    if gid.startswith("c"):
        return f"CN{STATE}{gid[1:]}00000000"
    return f"MT{STATE}{gid[1:]}000000"

def laus(gids):
    key = os.environ.get("BLS_KEY")
    url = "https://api.bls.gov/publicAPI/" + ("v2" if key else "v1") + "/timeseries/data/"
    this = datetime.date.today().year
    series = {}
    for g in gids:
        for m in ("03", "04", "05", "06"):
            series[f"LAU{laus_area(g)}{m}"] = (g, m)
    ids = list(series)
    res = {}
    step = 50 if key else 25
    for i in range(0, len(ids), step):
        body = {"seriesid": ids[i:i + step], "startyear": str(this - 3), "endyear": str(this)}
        if key:
            body["registrationkey"] = key
        j = json.loads(get(url, json.dumps(body).encode()))
        if j.get("status") != "REQUEST_SUCCEEDED":
            raise RuntimeError("BLS: " + "; ".join(j.get("message", [])))
        for s in j["Results"]["series"]:
            g, m = series[s["seriesID"]]
            pts = [(int(d["year"]), int(d["period"][1:]), num(d["value"]), "P" in d.get("footnotes", [{}])[0].get("code", "") if d.get("footnotes") else False)
                   for d in s["data"] if d["period"].startswith("M") and d["period"] != "M13" and d["value"] not in ("-", "")]
            res.setdefault(g, {})[m] = sorted(pts)
        time.sleep(1)
    out = {}
    for g, ms in res.items():
        rate, unemp, emp, lf = (ms.get(k, []) for k in ("03", "04", "05", "06"))
        if not lf:
            continue
        y, mo, lfv, prelim = lf[-1]
        rmap = {(a, b): v for a, b, v, _ in rate}
        umap = {(a, b): v for a, b, v, _ in unemp}
        emap = {(a, b): v for a, b, v, _ in emp}
        lmap = {(a, b): v for a, b, v, _ in lf}
        # latest full calendar year average
        full = max((yy for yy in {a for a, _, _, _ in lf} if all((yy, m) in lmap for m in range(1, 13))), default=None)
        annual = None
        if full:
            lfa = sum(lmap[(full, m)] for m in range(1, 13)) / 12
            ua = sum(umap.get((full, m), 0) for m in range(1, 13)) / 12
            ea = sum(emap.get((full, m), 0) for m in range(1, 13)) / 12
            prev = None
            if all((full - 1, m) in lmap for m in range(1, 13)):
                pl = sum(lmap[(full - 1, m)] for m in range(1, 13)) / 12
                pu = sum(umap.get((full - 1, m), 0) for m in range(1, 13)) / 12
                prev = {"labor_force": round(pl), "rate": round(pu / pl * 100, 1)}
            annual = {"year": full, "labor_force": round(lfa), "employed": round(ea), "unemployed": round(ua),
                      "rate": round(ua / lfa * 100, 1), "prev": prev}
        trend = [[f"{a}-{b:02d}", rmap.get((a, b))] for a, b, _, _ in lf][-25:]
        yago = (y - 1, mo)
        out[g] = {"latest": {"month": f"{y}-{mo:02d}", "preliminary": bool(prelim), "rate": rmap.get((y, mo)),
                             "labor_force": lfv, "employed": emap.get((y, mo)), "unemployed": umap.get((y, mo)),
                             "rate_year_ago": rmap.get(yago), "labor_force_year_ago": lmap.get(yago)},
                  "annual": annual, "trend": trend}
    return out

# ---------------- QCEW (BLS with OESC) ----------------
SECTORS = {
    "11": "Farming, forestry, fishing and hunting", "21": "Mining, oil and gas", "22": "Utilities",
    "23": "Construction", "31-33": "Manufacturing", "42": "Wholesale trade", "44-45": "Retail trade",
    "48-49": "Transportation and warehousing", "51": "Information", "52": "Finance and insurance",
    "53": "Real estate", "54": "Professional and technical services", "55": "Company management",
    "56": "Administrative and support services", "61": "Educational services", "62": "Health care and social assistance",
    "71": "Arts, entertainment and recreation", "72": "Hotels and restaurants", "81": "Other services",
    "99": "Unclassified",
}

def qcew_area(gid):
    if gid == "state":
        return f"{STATE}000"
    if gid.startswith("c"):
        return f"{STATE}{gid[1:]}"
    return "C" + gid[1:5]

def qcew_year():
    this = datetime.date.today().year
    for y in range(this - 1, this - 4, -1):
        try:
            t = get(f"https://data.bls.gov/cew/data/api/{y}/a/area/{STATE}000.csv", tries=2)
            if "area_fips" in t and len(t) > 500:
                return y
        except Exception:
            continue
    raise RuntimeError("No QCEW annual data found")

def qcew(gids, y):
    out = {}
    for g in gids:
        try:
            t = get(f"https://data.bls.gov/cew/data/api/{y}/a/area/{qcew_area(g)}.csv")
        except Exception as e:
            log.append(f"QCEW {g}: {e}")
            continue
        rows = list(csv.DictReader(io.StringIO(t)))
        tot = [r for r in rows if r["own_code"] == "5" and r["industry_code"] == "10"]
        allown = [r for r in rows if r["own_code"] == "0" and r["industry_code"] == "10"]
        sect = [r for r in rows if r["own_code"] == "5" and r["industry_code"] in SECTORS]
        def rec(r):
            hidden = r.get("disclosure_code", "").strip() == "N"
            return {"estabs": num(r["annual_avg_estabs"]), "jobs": None if hidden else num(r["annual_avg_emplvl"]),
                    "avg_pay": None if hidden else num(r["avg_annual_pay"]),
                    "jobs_chg_pct": None if hidden else num(r.get("oty_annual_avg_emplvl_pct_chg")),
                    "estabs_chg": num(r.get("oty_annual_avg_estabs_chg"))}
        d = {"year": y}
        if tot:
            d["private"] = rec(tot[0])
        if allown:
            d["all"] = rec(allown[0])
        secs = []
        for r in sect:
            x = rec(r)
            x["code"] = r["industry_code"]; x["name"] = SECTORS[r["industry_code"]]
            secs.append(x)
        secs.sort(key=lambda s: (s["jobs"] is None, -(s["jobs"] or 0)))
        d["sectors"] = secs
        d["hidden_sectors"] = sum(1 for s in secs if s["jobs"] is None)
        out[g] = d
        time.sleep(0.3)
    return out

def step(label, fn, *a):
    try:
        return fn(*a)
    except Exception as e:
        msg = f"{label} failed: {type(e).__name__}: {e}"
        log.append(msg)
        print("::error::" + msg.replace("\n", " ")[:900], flush=True)
        return None

def main():
    y = step("ACS year", acs_year) or datetime.date.today().year - 2
    codes = step("ACS variables", acs_vars, y) or {}
    people = step("ACS data", acs_pull, y, codes) or {}
    prev = {}
    try:  # population five years earlier (non-overlapping 5-year estimates)
        pc = {"population": codes["population"]}
        p5 = acs_vars(y - 5).get("population")
        if p5:
            prev = acs_pull(y - 5, {"population": p5})
    except Exception as e:
        log.append(f"ACS {y-5}: {e}")
    for g, d in people.items():
        d["population_prev"] = (prev.get(g) or {}).get("population")
    counties = sorted(g for g in people if g.startswith("c")) or ["c%03d" % i for i in range(1, 154, 2)]
    gids = ["state"] + counties + ["m" + m for m in METROS]
    work = step("BLS LAUS", laus, gids) or {}
    qy = step("QCEW year", qcew_year)
    jobs = (step("QCEW data", qcew, gids, qy) if qy else None) or {}
    areas = []
    for g in gids:
        nm = people.get(g, {}).get("name", g)
        short = nm.replace(", Oklahoma", "").replace(", OK Metro Area", "").replace(" Metro Area", "")
        if g.startswith("m"):
            short = METROS[g[1:]]
        elif g == "state":
            short = "Oklahoma (statewide)"
        areas.append({"id": g, "kind": "state" if g == "state" else ("metro" if g.startswith("m") else "county"),
                      "name": short, "census_name": nm, "people": people.get(g), "work": work.get(g), "jobs": jobs.get(g)})
    doc = {
        "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        "sources": {
            "acs": {"name": f"U.S. Census Bureau, American Community Survey {y-4}–{y} 5-year estimates (data profiles)",
                    "years": f"{y-4}–{y}", "prev_years": f"{y-9}–{y-5}", "url": "https://data.census.gov/"},
            "laus": {"name": "U.S. Bureau of Labor Statistics, Local Area Unemployment Statistics, produced with the Oklahoma Employment Security Commission (not seasonally adjusted)",
                     "url": "https://www.bls.gov/lau/"},
            "qcew": {"name": f"U.S. Bureau of Labor Statistics, Quarterly Census of Employment and Wages, {qy} annual averages, produced with the Oklahoma Employment Security Commission",
                     "year": qy, "url": "https://www.bls.gov/cew/"},
        },
        "acs_variables": codes,
        "notes": log,
        "areas": areas,
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(doc, f, separators=(",", ":"))
    print(f"::notice::acs_codes={json.dumps(codes)}")
    print(f"::notice::areas={len(areas)} acs={y} qcew={qy} people={len(people)} work={len(work)} jobs={len(jobs)} notes={'; '.join(log)[:700]}")
    print(f"Wrote {OUT}: {len(areas)} areas, ACS {y}, QCEW {qy}; notes: {log}")

if __name__ == "__main__":
    main()
