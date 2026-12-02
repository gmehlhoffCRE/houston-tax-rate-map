"""
Foreign-Trade Zone prospects from Harris Central Appraisal District business personal property records.

  python build_inventory_prospects.py --pp raw/hcad_pp/x --embed out8 --ftz layers_out/web/data/layers/ftz.json \
      --out prospects/hcad_inventory_2026.csv [--min 1000000]

Inputs (HCAD Property Downloads, CAMA <year>, "Personal Property Data" PP_files.zip and "Code Descriptions"):
  t_business_acct.txt    one row per business account: owner, business name, site and mailing address, phone, SIC,
                         schedule (A business personal property, N stored products, L light manufacturing, V general
                         industrial, Q dealer inventory...), assessed value, taxing units (jurs)
  t_business_detail.txt  assessed value by department group: I inventory, RAW raw materials, WIP work in progress,
                         S supplies, FF, ME, C, V, LI, MISC ...
  t_jur_exempt.txt       exemptions by taxing unit: FPT freeport, FTZ foreign-trade zone, GIT goods in transit,
                         IFC interstate or foreign commerce, CBD customs bonded, TOT total ...
  t_jur_tax_dist_exempt_value_rate.txt   tax rate per $100 by taxing unit (curr = current tax year)

For each account with inventory + raw materials + work in progress >= --min:
  inventory exempt in each taxing unit = FPT + FTZ + GIT + IFC + CBD + GCC exemptions there (capped at the inventory)
  share of the account in each taxing unit = that unit's appraised value / the account's largest unit value
                         (t_jur_value; accounts spread over several school districts or cities, such as pipelines)
  est. tax on inventory = sum over the account's taxing units of rate x (inventory x share - exempt inventory there)
  eff_rate = est. tax / inventory x 100 (per $100 of inventory, after the account's own exemptions)
Values are the year's noticed (not yet certified) assessed values as rendered by the business on Jan 1.
Site addresses are matched to the map's parcel records for coordinates; the nearest FTZ point (grantee, subzone or
site) comes from the map's ftz.json layer.
"""
import argparse, csv, glob, json, math, os, re, sys
from collections import defaultdict

csv.field_size_limit(10 ** 9)
INV = ("I", "RAW", "WIP")
INV_EX = {"FPT", "FTZ", "GIT", "IFC", "CBD", "GCC"}


def rows(path):
    with open(path, encoding="latin-1", newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            yield {k: (v or "").strip() for k, v in r.items() if k}


def num(v):
    try:
        return float(v)
    except ValueError:
        return 0.0


SUF = {"STREET": "ST", "DRIVE": "DR", "ROAD": "RD", "AVENUE": "AVE", "BOULEVARD": "BLVD", "LANE": "LN",
       "PARKWAY": "PKWY", "HIGHWAY": "HWY", "FREEWAY": "FWY", "COURT": "CT", "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W"}


def norm(a):
    a = re.sub(r"[.,#]", " ", (a or "").upper())
    a = re.sub(r"\b(STE|SUITE|UNIT|BLDG|BUILDING)\b.*$", "", a)
    return " ".join(SUF.get(w, w) for w in a.split())


def miles(a, b):
    return math.hypot((a[0] - b[0]) * 60.0, (a[1] - b[1]) * 69.0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pp", required=True)
    ap.add_argument("--embed", help="parcel build folder (bucket/shards) for coordinates")
    ap.add_argument("--ftz", help="ftz.json layer")
    ap.add_argument("--out", required=True)
    ap.add_argument("--min", type=float, default=1_000_000)
    a = ap.parse_args()
    P = lambda n: os.path.join(a.pp, n)

    inv = defaultdict(lambda: defaultdict(float))
    for r in rows(P("t_business_detail.txt")):
        g = r["dept_grp"]
        if g in INV:
            inv[r["acct"]][g] += num(r["asd_val"])
    keep = {k for k, v in inv.items() if sum(v.values()) >= a.min}
    print(f"{len(keep):,} accounts with inventory, raw materials and work in progress >= ${a.min:,.0f}")

    rate = {}
    for r in rows(P("t_jur_tax_dist_exempt_value_rate.txt")):
        rate.setdefault(r["tax_dist"], (num(r["curr"]), r["name"]))
    ex = defaultdict(lambda: defaultdict(float))       # acct -> unit -> exempt inventory
    cats = defaultdict(set); fpt_pct = defaultdict(float); total_ex = set()
    for r in rows(P("t_jur_exempt.txt")):
        ac = r["acct"]
        if ac not in keep:
            continue
        c = r["exempt_cat"]
        if c == "TOT":
            total_ex.add(ac)
        if c in INV_EX:
            ex[ac][r["tax_dist"]] += num(r["exempt_val"]); cats[ac].add(c)
            if c == "FPT":
                fpt_pct[ac] = max(fpt_pct[ac], num(r["pct_exempt"]))

    share = defaultdict(dict)
    for r in rows(P("t_jur_value.txt")):
        if r["acct"] in keep:
            share[r["acct"]][r["tax_dist"]] = num(r["appraised_val"])     # "Not Certified" -> 0 -> treated as 100%
    for ac, d in share.items():
        m = max(d.values(), default=0)
        share[ac] = {u: (v / m if m else 1.0) for u, v in d.items()}

    loc, loc_a = {}, defaultdict(list)
    if a.embed:
        for f in glob.glob(os.path.join(a.embed, "bucket", "shards", "a", "*.json")):
            for r in json.load(open(f))["r"]:
                if r[9] is None or not r[2]:
                    continue
                k = norm(r[2]); p = (r[9] / 1e5, r[10] / 1e5)
                loc.setdefault((k, (r[3] or "").upper().strip()), p); loc_a[k].append(p)
    ftz = json.load(open(a.ftz))["features"] if a.ftz else []

    out = []
    for r in rows(P("t_business_acct.txt")):
        ac = r["acct"]
        if ac not in keep or ac in total_ex:
            continue
        v = inv[ac]; tot = sum(v.values())
        units = r["jurs"].split()
        sh = share.get(ac, {})
        tax = sum(rate.get(u, (0, ""))[0] / 100 * max(0.0, tot * sh.get(u, 1.0) - ex[ac].get(u, 0.0)) for u in units)
        exempt_county = min(tot, ex[ac].get("040", max(ex[ac].values(), default=0.0)))
        k = norm(r["site_addr"]); p = loc.get((k, r["site_city"].upper()))
        if p is None and len({(round(x, 3), round(y, 3)) for x, y in loc_a.get(k, [])}) == 1:
            p = loc_a[k][0]
        near = min(((miles(p, f["geometry"]["coordinates"]), f["properties"]) for f in ftz), key=lambda q: q[0], default=None) if p else None
        out.append({
            "hcad_acct": ac, "owner": r["name"], "business": r["bus_name"], "site_addr": r["site_addr"], "site_city": r["site_city"],
            "site_zip": r["site_zip"], "mail_to": r["mailto"], "mail_addr": " ".join(x for x in (r["mail_addr_1"], r["mail_addr_2"]) if x),
            "mail_city": r["mail_city"], "mail_state": r["mail_state"], "mail_zip": r["mail_zip"], "phone": r["phone"],
            "sic": r["sic"], "industry": r["sic_dscr"], "schedule": r["sched_code_dscr"], "sqft": int(num(r["sqft"])),
            "inventory": round(v["I"]), "raw": round(v["RAW"]), "wip": round(v["WIP"]), "total_inv": round(tot),
            "bpp_total": round(num(r["asd_val"])), "freeport_pct": round(fpt_pct.get(ac, 0.0), 2),
            "exempt_inv_county": round(exempt_county), "has_ftz": int("FTZ" in cats[ac]), "has_freeport": int("FPT" in cats[ac]),
            "other_ex": ",".join(sorted(cats[ac] - {"FTZ", "FPT"})), "est_tax": round(tax), "eff_rate": round(tax / tot * 100, 4) if tot else 0,
            "units": len(units), "lon": round(p[0], 5) if p else "", "lat": round(p[1], 5) if p else "",
            "ftz_near": (near[1].get("name") or "") + (f" (FTZ {near[1].get('zone')})" if near and near[1].get("zone") else "") if near else "",
            "ftz_mi": round(near[0], 1) if near else "", "agent": r["agent_id"], "value_status": r["value_status"],
        })
    out.sort(key=lambda d: -d["est_tax"])
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0])); w.writeheader(); w.writerows(out)
    located = sum(1 for d in out if d["lat"] != "")
    print(f"{len(out):,} accounts -> {a.out}; located {located:,}; in an FTZ {sum(d['has_ftz'] for d in out)}; "
          f"freeport {sum(d['has_freeport'] for d in out):,}; est. tax on inventory ${sum(d['est_tax'] for d in out) / 1e6:,.0f}M a year")


if __name__ == "__main__":
    main()
