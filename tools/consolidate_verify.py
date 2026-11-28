# -*- coding: utf-8 -*-
"""验收：桶内计数、抽样下载 sha256、源对话消息数不变。"""
import asyncio
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import tgshelf  # noqa: E402

BUCKET = 4451716465
STATE = ROOT / "state" / "consolidate"
TMP = ROOT / "tmp_dl" / "verify"
SRC_IDS = {"Work in class": -4965002510, "Galgame": -1002931098046,
           "💾": -4707309822, "Pictures": -4854194654,
           "Some tools and softwares": -1002852648885,
           "hh": -1002950055949, "文档": -1002994021479}


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


async def main():
    cfg = json.loads((ROOT / "bucket.json").read_text(encoding="utf-8"))
    topics = {k: v for k, v in cfg["topics"].items() if k != "General"}
    baseline = json.loads((STATE / "baseline.json").read_text(encoding="utf-8"))
    out = {}

    async with tgshelf.open_client(None) as client:
        peer = await client.get_entity(BUCKET)
        bm = await client.get_messages(peer, limit=0)
        out["bucket_total"] = bm.total
        print(f"bucket total_messages = {bm.total}")

        # 分话题计数 + 收集候选样本
        per_topic = {}
        cand = []
        for name, tid in topics.items():
            n = 0
            total_bytes = 0
            async for m in client.iter_messages(peer, reply_to=tid):
                f = getattr(m, "file", None)
                if not f:
                    continue
                n += 1
                total_bytes += int(f.size or 0)
                cand.append({"topic": name, "tid": tid, "id": m.id,
                             "name": f.name or f"<photo {m.id}>", "size": int(f.size or 0)})
            per_topic[name] = {"files": n, "bytes": total_bytes}
            print(f"  {name:<9} files={n:<4} {total_bytes/1024**3:.2f} GB")
        out["per_topic"] = per_topic
        out["forwarded_total"] = sum(v["files"] for v in per_topic.values())

        # 源对话消息数（复制后）
        after = {}
        for title, did in SRC_IDS.items():
            ent = await client.get_entity(did)
            t = (await client.get_messages(ent, limit=0)).total
            after[title] = t
            flag = "OK" if baseline.get(title) == t else "CHANGED!"
            print(f"  {title:<24} before={baseline.get(title)} after={t} {flag}")
        out["baseline"] = baseline
        out["after"] = after
        out["unchanged"] = all(baseline.get(k) == v for k, v in after.items())

        # 抽 3 个样本：>1GB / 中等 / <10MB
        big = [c for c in cand if c["size"] > 1024 ** 3]
        mid = [c for c in cand if 100 * 1024 ** 2 < c["size"] < 700 * 1024 ** 2]
        small = [c for c in cand if c["size"] < 10 * 1024 ** 2 and c["size"] > 0]
        picks = []
        if big:
            picks.append(big[0])
        if mid:
            picks.append(mid[0])
        if small:
            picks.append(sorted(small, key=lambda x: -x["size"])[0])
        out["samples"] = picks
        for p in picks:
            print(f"sample: {p['topic']} / {p['name']} / {p['size']} / id={p['id']}")

    # 下载 + 校验（走 tgshelf.py get，真跑 CLI）
    TMP.mkdir(parents=True, exist_ok=True)
    results = []
    for p in out["samples"]:
        dest = TMP / p["topic"]
        cmd = [sys.executable, str(ROOT / "tgshelf.py"), "get", str(p["id"]),
               "--topic", str(p["tid"]), "--dest", str(dest)]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        files = [x for x in dest.rglob("*") if x.is_file()]
        got = max(files, key=lambda x: x.stat().st_size) if files else None
        rec = {"topic": p["topic"], "name": p["name"], "msg_id": p["id"],
               "expect_size": p["size"], "rc": r.returncode,
               "stdout_tail": (r.stdout or "").strip().splitlines()[-2:],
               "stderr_tail": (r.stderr or "").strip().splitlines()[-2:]}
        if got:
            rec["file"] = got.name
            rec["got_size"] = got.stat().st_size
            rec["sha256"] = sha256(got)
            rec["size_match"] = rec["got_size"] == p["size"]
            got.unlink()
            print(f"  {p['name']}: {rec['got_size']} vs {p['size']} "
                  f"match={rec['size_match']} sha256={rec['sha256'][:16]}…")
        else:
            rec["size_match"] = False
            print(f"  {p['name']}: DOWNLOAD FAILED rc={r.returncode} {r.stderr[-200:]}")
        results.append(rec)
    out["downloads"] = results
    for d in TMP.rglob("*"):
        if d.is_dir():
            try:
                d.rmdir()
            except OSError:
                pass
    try:
        TMP.rmdir()
    except OSError:
        pass

    (STATE / "verify.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    print("verify written")


asyncio.run(main())
