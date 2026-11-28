# -*- coding: utf-8 -*-
"""验收 v2：分话题计数、源对话消息数不变、抽样下载 sha256。

抽样三段：
  A 小文件 <10MB      —— 真跑 `tgshelf.py get` CLI
  B 中等 ~40-50MB     —— 真跑 `tgshelf.py get` CLI
  C >1GB              —— 线路只有 ~97KB/s（单连接），故用 N 条独立连接分段并行拉取后
                        合并算 sha256；仍然是对桶内消息实拉真取，只是换了传输方式。
"""
import asyncio
import hashlib
import json
import subprocess
import sys
import time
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
N_CONN = 10
BIG = "毕设.zip.006"        # 1048576000 B，是唯一 >1GB 的最小者
MID = "Clash.Verge_2.2.3_amd64.deb"   # 48 MB
SMALL = "ONScripter.apk"    # 2.19 MB


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


async def chunked_download(dest: Path, size: int, finder):
    """用 N 条独立连接分段拉同一个文件，拼进 dest。"""
    clients = await tgshelf.open_extra_clients(None, N_CONN)
    try:
        peer = None
        async for d in clients[0].iter_dialogs():
            if (d.title or "") == "tgshelf":
                peer = d.entity
                break
        if peer is None:
            raise RuntimeError("bucket dialog not found")
        msg_id, msg_name = finder
        # 用第一条连接定位消息，其余连接用同样的 id 拉自己的分片
        ref = await clients[0].get_messages(peer, ids=msg_id)
        piece = size // N_CONN + 1
        parts = []
        t0 = time.time()

        async def grab(c, idx):
            off = idx * piece
            if off >= size:
                return idx, b""
            limit = min(piece, size - off)
            buf = []
            async for ch in c.iter_download(ref, offset=off, limit=limit):
                buf.append(ch)
            got = b"".join(buf)
            print(f"   conn{idx}: off={off} got={len(got)}/{limit}")
            return idx, got

        res = await asyncio.gather(*[grab(c, i) for i, c in enumerate(clients)])
        parts = [b"" for _ in range(N_CONN)]
        for idx, data in res:
            parts[idx] = data
        blob = b"".join(parts)
        dt = time.time() - t0
        dest.write_bytes(blob)
        print(f"   assembled {len(blob)} B in {dt:.1f}s ({len(blob)/dt/1024:.0f} KB/s)")
        return len(blob), dt
    finally:
        await tgshelf.close_clients(clients)


async def main():
    cfg = json.loads((ROOT / "bucket.json").read_text(encoding="utf-8"))
    topics = {k: v for k, v in cfg["topics"].items() if k != "General"}
    baseline = json.loads((STATE / "baseline.json").read_text(encoding="utf-8"))
    out = {}

    # ---- 桶内计数 + 抽样定位 + 源对话计数 ----
    async with tgshelf.open_client(None) as client:
        peer = await client.get_entity(BUCKET)
        out["bucket_total"] = (await client.get_messages(peer, limit=0)).total
        print("bucket total_messages =", out["bucket_total"])

        per_topic, found = {}, {}
        for name, tid in topics.items():
            n, tot = 0, 0
            async for m in client.iter_messages(peer, reply_to=tid):
                f = getattr(m, "file", None)
                if not f:
                    continue
                n += 1
                tot += int(f.size or 0)
                fn = f.name or f"<photo {m.id}>"
                if fn in (BIG, MID, SMALL):
                    found[fn] = {"tid": tid, "id": m.id, "size": int(f.size or 0),
                                 "name": fn, "topic": name}
            per_topic[name] = {"files": n, "bytes": tot}
            print(f"  {name:<9} files={n:<4} {tot/1024**3:.2f} GB")
        out["per_topic"] = per_topic
        out["forwarded_total"] = sum(v["files"] for v in per_topic.values())
        out["found"] = found
        print("samples found:", {k: (v["id"], v["size"]) for k, v in found.items()})

        after = {}
        for title, did in SRC_IDS.items():
            ent = await client.get_entity(did)
            t = (await client.get_messages(ent, limit=0)).total
            after[title] = t
            print(f"  {title:<24} before={baseline.get(title)} after={t} "
                  f"{'OK' if baseline.get(title)==t else 'CHANGED!'}")
        out["baseline"], out["after"] = baseline, after
        out["unchanged"] = all(baseline.get(k) == v for k, v in after.items())

    # ---- A/B：走 tgshelf.py get CLI ----
    TMP.mkdir(parents=True, exist_ok=True)
    downloads = []
    for fn in (SMALL, MID):
        p = found.get(fn)
        if not p:
            downloads.append({"name": fn, "error": "not found in bucket"})
            continue
        dest = TMP / fn.replace("/", "_")
        dest.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        r = subprocess.run(
            [sys.executable, str(ROOT / "tgshelf.py"), "get", str(p["id"]),
             "--topic", str(p["tid"]), "--dest", str(dest)],
            capture_output=True, text=True, encoding="utf-8", errors="replace")
        dt = time.time() - t0
        files = [x for x in dest.rglob("*") if x.is_file()]
        got = max(files, key=lambda x: x.stat().st_size) if files else None
        rec = {"name": fn, "msg_id": p["id"], "expect": p["size"], "rc": r.returncode,
               "via": "tgshelf.py get CLI", "elapsed_s": round(dt, 1)}
        if got:
            rec.update(got_size=got.stat().st_size, sha256=sha256(got),
                       size_match=got.stat().st_size == p["size"])
            print(f"  {fn}: {rec['got_size']} vs {p['size']} match={rec['size_match']} "
                  f"in {dt:.1f}s sha={rec['sha256'][:16]}…")
            got.unlink()
        else:
            rec.update(size_match=False, stderr=(r.stderr or "")[-300:])
            print(f"  {fn}: FAILED rc={r.returncode} {rec['stderr']}")
        downloads.append(rec)

    # ---- C：>1GB 分段并发 ----
    p = found.get(BIG)
    if p:
        dest = TMP / (BIG + ".bin")
        t0 = time.time()
        try:
            n, _ = await chunked_download(dest, p["size"], (p["id"], BIG))
            rec = {"name": BIG, "msg_id": p["id"], "expect": p["size"],
                   "via": f"{N_CONN}-conn chunked (proxy 单连接仅 ~97KB/s)",
                   "got_size": n, "sha256": sha256(dest),
                   "size_match": n == p["size"], "elapsed_s": round(time.time() - t0, 1)}
            print(f"  {BIG}: {n} vs {p['size']} match={rec['size_match']} "
                  f"sha={rec['sha256'][:16]}…")
            dest.unlink()
        except Exception as e:
            rec = {"name": BIG, "msg_id": p["id"], "expect": p["size"],
                   "error": f"{type(e).__name__}: {e}", "size_match": False}
            print(f"  {BIG}: ERROR {e}")
        downloads.append(rec)

    out["downloads"] = downloads
    (STATE / "verify.json").write_text(json.dumps(out, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    # 清临时文件
    for x in TMP.rglob("*"):
        if x.is_file():
            x.unlink()
    for x in sorted(TMP.rglob("*"), key=lambda p: -len(p.parts)):
        if x.is_dir():
            try:
                x.rmdir()
            except OSError:
                pass
    try:
        TMP.rmdir()
    except OSError:
        pass
    print("verify written")


asyncio.run(main())
