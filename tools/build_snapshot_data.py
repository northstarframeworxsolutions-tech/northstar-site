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

# ---------------- ACS 5-year detailed tables (summary file, no key) ----------------
# The Census API now asks for a key, so we read the public ACS summary files instead
# and use the API's free metadata only to confirm each column's label.
SF = "https://www2.census.gov/programs-surveys/acs/summary_file/{y}/table-based-SF/data/5YRData/acsdt5y{y}-{t}.dat"
# table: {name: [label endings to add up]}; a name ending in _total is the denominator
ACS_TABLES = {
    "b01003": {"population": ["Estimate!!Total"]},
    "b01002": {"median_age": ["Estimate!!Median age --!!Total:"]},
    "b19013": {"median_household_income": ["Estimate!!Median household income in the past 12 months (in {y} inflation-adjusted dollars)"]},
    "b17001": {"poverty_total": ["Estimate!!Total:"], "poverty": ["Estimate!!Total:!!Income in the past 12 months below poverty level:"]},
    "b23025": {"lf_total": ["Estimate!!Total:"], "lf": ["Estimate!!Total:!!In labor force:!!Civilian labor force:"]},
    "b08013": {"commute_agg": ["Estimate!!Aggregate travel time to work (in minutes):"]},
    "b08303": {"commute_workers": ["Estimate!!Total:"]},
    "b15003": {"ed_total": ["Estimate!!Total:"],
               "hs_plus": ["Regular high school diploma", "GED or alternative credential", "Some college, less than 1 year",
                           "Some college, 1 or more years, no degree", "Associate's degree", "Bachelor's degree",
                           "Master's degree", "Professional school degree", "Doctorate degree"],
               "ba_plus": ["Bachelor's degree", "Master's degree", "Professional school degree", "Doctorate degree"]},
    "b28002": {"net_total": ["Estimate!!Total:"], "broadband": ["Estimate!!Total:!!With an Internet subscription:!!Broadband of any type"]},
    "b27010": {"ins_total": ["Estimate!!Total:"], "uninsured": ["No health insurance coverage"]},
}

def acs_year():
    this = datetime.date.today().year
    for y in range(this - 1, this - 5, -1):
        try:
            req = urllib.request.Request(SF.format(y=y, t="b01003"), headers=dict(UA, Range="bytes=0-200"))
            with urllib.request.urlopen(req, timeout=60) as r:
                if not r.read(50).startswith(b"GEO_ID"):
                    raise RuntimeError("not a summary file")
            get(f"https://api.census.gov/data/{y}/acs/acs5/groups/B01003.json", tries=2)
            return y
        except Exception as e:
            log.append(f"ACS {y} not used: {e}")
            continue
    raise RuntimeError("No ACS 5-year summary file found")

def acs_columns(y, t, want):
    meta = json.loads(get(f"https://api.census.gov/data/{y}/acs/acs5/groups/{t.upper()}.json"))["variables"]
    cols = {}
    for name, ends in want.items():
        picked = []
        for e in ends:
            e = e.format(y=y)
            for code, d in meta.items():
                if not code.endswith("E") or code.endswith("_E"):
                    continue
                lab = d.get("label", "").replace("\u2019", "'").replace(":", "")
                e2 = e.replace(":", "")
                ok = lab == e2 if e2.startswith("Estimate!!") else lab.endswith("!!" + e2)
                if ok:
                    picked.append(code)
        if not picked:
            log.append(f"ACS {t}: no column for {name}")
            print(f"::warning::ACS {t}: no column matched {name}")
            continue
        # API code B15003_022E -> summary file column B15003_E022
        cols[name] = sorted({c[:-1].split("_")[0] + "_E" + c[:-1].split("_")[1] for c in picked})
    return cols

def acs_pull(y, gidmap):
    """gidmap: GEO_ID -> our id"""
    raw = {}
    for t, want in ACS_TABLES.items():
        cols = acs_columns(y, t, want)
        req = urllib.request.Request(SF.format(y=y, t=t), headers=UA)
        with urllib.request.urlopen(req, timeout=600) as r:
            head = r.readline().decode().strip().split("|")
            idx = {c: i for i, c in enumerate(head)}
            for line in r:
                if not (line.startswith(b"0500000US40") or line.startswith(b"0400000US40|") or line.startswith(b"310")):
                    continue
                f = line.decode().rstrip("\r\n").split("|")
                g = gidmap.get(f[0])
                if not g:
                    continue
                d = raw.setdefault(g, {})
                for name, cs in cols.items():
                    vals = [num(f[idx[c]]) for c in cs]
                    d[name] = None if any(v is None for v in vals) else sum(vals)
        time.sleep(1)
    out = {}
    pct = lambda a, b: None if a is None or not b else round(a / b * 100, 1)
    for g, d in raw.items():
        out[g] = {
            "population_acs": d.get("population"), "median_age": d.get("median_age"),
            "median_household_income": d.get("median_household_income"),
            "poverty_pct": pct(d.get("poverty"), d.get("poverty_total")),
            "lfpr_pct": pct(d.get("lf"), d.get("lf_total")),
            "commute_min": None if not d.get("commute_workers") or d.get("commute_agg") is None else round(d["commute_agg"] / d["commute_workers"], 1),
            "hs_plus_pct": pct(d.get("hs_plus"), d.get("ed_total")),
            "ba_plus_pct": pct(d.get("ba_plus"), d.get("ed_total")),
            "broadband_pct": pct(d.get("broadband"), d.get("net_total")),
            "uninsured_pct": pct(d.get("uninsured"), d.get("ins_total")),
        }
    return out

# ---------------- Population estimates (Census PEP, no key) ----------------
def pep():
    this = datetime.date.today().year
    for v in range(this - 1, this - 4, -1):
        base = f"https://www2.census.gov/programs-surveys/popest/datasets/2020-{v}"
        try:
            t = get(f"{base}/counties/totals/co-est{v}-alldata.csv", tries=2)
        except Exception:
            continue
        t = t.encode("latin-1", "ignore").decode("utf-8", "ignore") if "\ufffd" in t else t
        out, names = {}, {}
        for r in csv.DictReader(io.StringIO(t)):
            if r["STATE"] != STATE:
                continue
            g = "state" if r["SUMLEV"] == "040" else "c" + r["COUNTY"]
            out[g] = {"pop": num(r[f"POPESTIMATE{v}"]), "pop_base": num(r["ESTIMATESBASE2020"]), "pop_prev": num(r[f"POPESTIMATE{v-1}"])}
            names[g] = r["CTYNAME"]
        metro_counties = {}
        try:
            t2 = get(f"{base}/metro/totals/cbsa-est{v}-alldata.csv", tries=2)
            for r in csv.DictReader(io.StringIO(t2.encode("utf-8", "ignore").decode("utf-8"))):
                if r["CBSA"] not in METROS:
                    continue
                if r["LSAD"].startswith("Metropolitan"):
                    out["m" + r["CBSA"]] = {"pop": num(r[f"POPESTIMATE{v}"]), "pop_base": num(r["ESTIMATESBASE2020"]), "pop_prev": num(r[f"POPESTIMATE{v-1}"])}
                elif r.get("STCOU"):
                    metro_counties.setdefault(r["CBSA"], []).append(r["NAME"].replace(", Oklahoma", "").replace(", OK", ""))
        except Exception as e:
            log.append(f"PEP metros: {e}")
        return v, out, names, metro_counties
    raise RuntimeError("No county population estimates found")

# ---------------- Business applications (Census BFS, no key) ----------------
def xlsx_rows(blob):
    import zipfile, re
    import xml.etree.ElementTree as ET
    z = zipfile.ZipFile(io.BytesIO(blob))
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
            shared.append("".join(x.text or "" for x in si.iter("{%s}t" % ns["m"])))
    sheet = sorted(n for n in z.namelist() if n.startswith("xl/worksheets/sheet"))[0]
    rows = []
    for row in ET.fromstring(z.read(sheet)).iter("{%s}row" % ns["m"]):
        vals = {}
        for c in row.findall("m:c", ns):
            col = re.match(r"[A-Z]+", c.get("r")).group()
            v = c.find("m:v", ns)
            if v is None:
                isx = c.find("m:is", ns)
                val = "".join(x.text or "" for x in isx.iter("{%s}t" % ns["m"])) if isx is not None else ""
            else:
                val = shared[int(v.text)] if c.get("t") == "s" else v.text
            vals[col] = val
        rows.append(vals)
    return rows

def bfs():
    req = urllib.request.Request("https://www.census.gov/econ/bfs/xlsx/bfs_county_apps_annual.xlsx", headers=UA)
    with urllib.request.urlopen(req, timeout=180) as r:
        rows = xlsx_rows(r.read())
    hi = next(i for i, r in enumerate(rows) if any(str(v).strip().upper() in ("STATE", "ST") for v in r.values()) and any("BA" in str(v).upper() for v in r.values()))
    head = {k: str(v).strip() for k, v in rows[hi].items()}
    inv = {v.upper(): k for k, v in head.items()}
    sf_col, cf_col = inv.get("STATE_FIPS"), inv.get("COUNTY_FIPS")
    years = sorted(int(v[2:]) for v in head.values() if v.upper().startswith("BA") and v[2:].isdigit())
    if not years:
        raise RuntimeError("BFS: no BAyyyy columns in " + ", ".join(head.values())[:300])
    y = years[-1]
    out = {}
    for r in rows[hi + 1:]:
        try:
            fips = "%02d%03d" % (int(float(r.get(sf_col))), int(float(r.get(cf_col))))
        except (TypeError, ValueError):
            continue
        if not fips.startswith(STATE):
            continue
        out["c" + fips[2:]] = {"apps": num(r.get(inv["BA%d" % y])), "apps_prev": num(r.get(inv.get("BA%d" % (y - 1), ""))),
                               "apps_2019": num(r.get(inv.get("BA2019", "")))}
    return y, out, list(head.values())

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
        body = {"seriesid": ids[i:i + step], "startyear": str(this - 4), "endyear": str(this)}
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
            res[g]["a" + m] = {int(d["year"]): num(d["value"]) for d in s["data"] if d["period"] == "M13"}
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
        a13 = {k: ms.get("a" + k, {}) for k in ("03", "04", "05", "06")}
        pub = sorted(yy for yy in a13["06"] if a13["06"].get(yy) and a13["03"].get(yy) is not None)
        full = max((yy for yy in {a for a, _, _, _ in lf} if all((yy, m) in lmap for m in range(1, 13))), default=None)
        annual = None
        if pub and (not full or pub[-1] >= full):
            yy = pub[-1]
            annual = {"year": yy, "published": True, "labor_force": a13["06"][yy], "employed": a13["05"].get(yy),
                      "unemployed": a13["04"].get(yy), "rate": a13["03"][yy],
                      "prev": {"labor_force": a13["06"].get(yy - 1), "rate": a13["03"].get(yy - 1)} if a13["06"].get(yy - 1) else None}
        elif full:
            lfa = sum(lmap[(full, m)] for m in range(1, 13)) / 12
            ua = sum(umap.get((full, m), 0) for m in range(1, 13)) / 12
            ea = sum(emap.get((full, m), 0) for m in range(1, 13)) / 12
            prev = None
            if all((full - 1, m) in lmap for m in range(1, 13)):
                pl = sum(lmap[(full - 1, m)] for m in range(1, 13)) / 12
                pu = sum(umap.get((full - 1, m), 0) for m in range(1, 13)) / 12
                prev = {"labor_force": round(pl), "rate": round(pu / pl * 100, 1)}
            annual = {"year": full, "published": False, "labor_force": round(lfa), "employed": round(ea), "unemployed": round(ua),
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
            return {"wages": None if hidden else num(r["total_annual_wages"]), "estabs": num(r["annual_avg_estabs"]), "jobs": None if hidden else num(r["annual_avg_emplvl"]),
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
        if not tot:
            combos = sorted({(r["own_code"], r["agglvl_code"]) for r in rows})
            log.append(f"QCEW {g}: no private total; rows {combos[:12]}")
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

def metro_from_counties(jobs, members, names):
    """Sum county QCEW figures into a metro when the metro file has no private detail."""
    inv = {v: k for k, v in names.items()}
    ids = [inv.get(n) for n in members]
    if not ids or None in ids or any(i not in jobs or "private" not in jobs[i] for i in ids):
        return None
    def add(recs):
        if any(r is None or r.get("jobs") is None or r.get("wages") is None for r in recs):
            return None
        j = sum(r["jobs"] for r in recs); w = sum(r["wages"] for r in recs)
        return {"estabs": sum(r["estabs"] or 0 for r in recs), "jobs": j, "wages": w, "avg_pay": round(w / j) if j else None,
                "jobs_chg_pct": None, "estabs_chg": None}
    priv = add([jobs[i]["private"] for i in ids])
    secs = []
    for code, name in SECTORS.items():
        recs = [next((s for s in jobs[i]["sectors"] if s["code"] == code), None) for i in ids]
        present = [r for r in recs if r is not None]
        if not present:
            continue
        x = add(present) if len(present) == len(recs) or all(r is not None for r in recs) else add(present)
        if x is None or any(r is None for r in recs) and False:
            x = {"estabs": sum(r["estabs"] or 0 for r in present), "jobs": None, "avg_pay": None}
        x.update(code=code, name=name)
        secs.append(x)
    secs.sort(key=lambda s: (s["jobs"] is None, -(s["jobs"] or 0)))
    return {"private": priv, "sectors": secs, "hidden_sectors": sum(1 for s in secs if s["jobs"] is None), "summed_from_counties": True}

def main():
    pv = step("Population estimates", pep)
    pep_year, popd, cnames, metro_counties = pv if pv else (None, {}, {}, {})
    counties = sorted(g for g in popd if g.startswith("c")) or ["c%03d" % i for i in range(1, 154, 2)]
    y = step("ACS year", acs_year) or datetime.date.today().year - 2
    gidmap = {"0400000US40": "state", **{"0500000US40" + g[1:]: g for g in counties}}
    for m in METROS:
        for pre in ("310M700US", "310M800US", "310M900US", "310M600US", "310M500US"):
            gidmap[pre + m] = "m" + m
    people = step("ACS data", acs_pull, y, gidmap) or {}
    bf = step("Business applications", bfs)
    bfs_year, apps = (bf[0], bf[1]) if bf else (None, {})
    for g in list(popd) + list(people):
        people.setdefault(g, {}).update(popd.get(g, {}))
    gids = ["state"] + counties + ["m" + m for m in METROS]
    work = step("BLS LAUS", laus, gids) or {}
    qy = step("QCEW year", qcew_year)
    jobs = (step("QCEW data", qcew, gids, qy) if qy else None) or {}
    for m in METROS:
        g = "m" + m
        if g in jobs and not jobs[g].get("private") and metro_counties.get(m):
            extra = step("QCEW metro sum " + m, metro_from_counties, jobs, metro_counties[m], cnames)
            if extra:
                jobs[g].update(extra)
    areas = []
    for g in gids:
        if g.startswith("m"):
            short = METROS[g[1:]]
        elif g == "state":
            short = "Oklahoma (statewide)"
        else:
            short = cnames.get(g, g)
        nm = short
        areas.append({"id": g, "kind": "state" if g == "state" else ("metro" if g.startswith("m") else "county"),
                      "name": short, "census_name": nm, "people": people.get(g), "work": work.get(g), "jobs": jobs.get(g),
                      "business_apps": apps.get(g) if g.startswith("c") else None,
                      "counties": metro_counties.get(g[1:]) if g.startswith("m") else None})
    doc = {
        "built": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d"),
        "sources": {
            "acs": {"name": f"U.S. Census Bureau, American Community Survey {y-4}–{y} 5-year estimates", "years": f"{y-4}–{y}",
                    "url": "https://www.census.gov/programs-surveys/acs"},
            "pep": {"name": f"U.S. Census Bureau, Population Estimates, Vintage {pep_year} (July 1, {pep_year})", "year": pep_year,
                    "url": "https://www.census.gov/programs-surveys/popest.html"},
            "bfs": {"name": f"U.S. Census Bureau, Business Formation Statistics, business applications by county, {bfs_year}", "year": bfs_year,
                    "url": "https://www.census.gov/econ/bfs/"},
            "laus": {"name": "U.S. Bureau of Labor Statistics, Local Area Unemployment Statistics, produced with the Oklahoma Employment Security Commission (not seasonally adjusted)",
                     "url": "https://www.bls.gov/lau/"},
            "qcew": {"name": f"U.S. Bureau of Labor Statistics, Quarterly Census of Employment and Wages, {qy} annual averages, produced with the Oklahoma Employment Security Commission",
                     "year": qy, "url": "https://www.bls.gov/cew/"},
        },
        
        "notes": log,
        "areas": areas,
    }
    # If a source failed this time, keep its figures from the last good run.
    try:
        prev = json.load(open(OUT))
    except Exception:
        prev = None
    if prev:
        pa = {x["id"]: x for x in prev.get("areas", [])}
        kept = set()
        for ar in areas:
            o = pa.get(ar["id"]) or {}
            if ar["name"] == ar["id"] and o.get("name"):
                ar["name"] = ar["census_name"] = o["name"]
            if ar["kind"] == "metro" and not ar.get("counties"):
                ar["counties"] = o.get("counties")
            for sec, src in (("work", "laus"), ("jobs", "qcew"), ("business_apps", "bfs")):
                if not ar.get(sec) and o.get(sec):
                    ar[sec] = o[sec]; kept.add(src)
            if not (ar.get("people") or {}).get("median_household_income") and (o.get("people") or {}).get("median_household_income"):
                keep = {k: v for k, v in o["people"].items() if k not in ("pop", "pop_base", "pop_prev")}
                ar["people"] = {**keep, **{k: v for k, v in (ar.get("people") or {}).items() if v is not None}}
                kept.add("acs")
            if not (ar.get("people") or {}).get("pop") and (o.get("people") or {}).get("pop"):
                for k in ("pop", "pop_base", "pop_prev"):
                    ar.setdefault("people", {})[k] = o["people"].get(k)
                kept.add("pep")
        if len(kept) == len(doc["sources"]):
            print("::error::Every source failed; data file left as it was.")
            sys.exit(1)
        for src in kept:
            doc["sources"][src] = prev["sources"].get(src, doc["sources"].get(src))
            log.append(f"{src}: kept figures from the previous run")
    for src in doc["sources"].values():
        src.setdefault("as_of", doc["built"])
    if prev:
        same_sources = {k: v.get("name") for k, v in prev.get("sources", {}).items()} == {k: v.get("name") for k, v in doc["sources"].items()}
        if same_sources and prev.get("areas") == json.loads(json.dumps(areas)):
            print("::notice::No new figures from any source; data file left as it was.")
            return
        # keep the gathered date of sources whose figures did not change
        for k, v in doc["sources"].items():
            o = prev.get("sources", {}).get(k)
            if o and o.get("name") == v.get("name") and k not in kept:
                sec = {"laus": "work", "qcew": "jobs", "bfs": "business_apps"}.get(k)
                if sec and all((pa.get(x["id"]) or {}).get(sec) == x.get(sec) for x in json.loads(json.dumps(areas))):
                    v["as_of"] = o.get("as_of", v["as_of"])
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(doc, f, separators=(",", ":"))
    if bf:
        print("::notice::bfs header=" + ", ".join(bf[2])[:600])
    print(f"::notice::areas={len(areas)} acs={y} qcew={qy} people={len(people)} pep={pep_year} bfs={bfs_year} apps={len(apps)} metros_pop={[g for g in popd if g.startswith('m')]} mc={metro_counties} work={len(work)} jobs={len(jobs)} notes={'; '.join(log)[:700]}")
    print(f"Wrote {OUT}: {len(areas)} areas, ACS {y}, QCEW {qy}; notes: {log}")

if __name__ == "__main__":
    main()
