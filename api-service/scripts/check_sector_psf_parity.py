"""Parity: sector_psf aggregate vs the site real buildProjectMarket (via ts_sector_psf_oracle.js). python scripts/check_sector_psf_parity.py"""
import json,subprocess,sys
sys.path.insert(0,"scripts"); sys.path.insert(0,".")
import backfill_site_aggregates as B
from app.siteplan import sanitize as SZ
import os
site=os.environ.get("HOMZ_SITE_DIR", r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\Homzrealtor-api")
feed="../data/feed/ggnSaleProperties.json"
o=json.loads(subprocess.run(["node","--max-old-space-size=4096","scripts/ts_sector_psf_oracle.js",feed,site],capture_output=True,text=True,check=True).stdout)
rows=json.load(open(feed,encoding="utf8"))["results"]
res=B.sector_psf([SZ.sanitize_listing(r) for r in rows])
bad=0
for t in set(o)|set(res):
    r=res.get(t); n=r["n"] if r else 0
    exp=o.get(t)
    got=({"sampleSize":n,"medianPsf":r["median"]} if r and n>=8 and r["median"] else None)
    if exp!=got: bad+=1; print(t,exp,got)
print("sectors",len(o),"diffs",bad)
