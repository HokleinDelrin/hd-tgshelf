# -*- coding: utf-8 -*-
"""按文件名关键词归类 + 按 (文件名, 字节数) 去重，产出映射表与复制计划。

输入 state/consolidate/inventory.json
输出 docs/整合映射-20261120.md、state/consolidate/plan.json
只读：不触碰 Telegram。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 源对话优先级：同名同大小重复时，保留先出现的这一份
SOURCE_ORDER = ["Work in class", "Galgame", "💾", "Pictures",
                "Some tools and softwares", "hh", "文档", "OtherGames"]

# 强制归「其他」
OTHER_FORCE = ["Super Naughty Maid", "社群审查", "乡村幻想", "1.剧情-Vol.0"]

# 工具
TOOL_KEYWORDS = ["Clash", "garbro", "GARbro", "Venera", "venera", ".apk", "_x64-setup.exe",
                 ".deb", "Mathtype", "typora安装包", "QQ9", "IDM", "Foxit", "FlashBrowser",
                 "KMS", "x86_64-8.1.0", "pandoc", "Steam++", "Cheat Engine", "ONScripter"]

# 学业
STUDY_KEYWORDS = ["毕设", "NLP", "大数据", "matrixcookbook", "dlbook", "B22042527",
                  "南邮", "大三下", "mathematical modeling", "Typora", "bolei", "简历",
                  "工程与社会", "科技英文写作", "软件测试", "数据采集与预处理",
                  "蓝桥杯", "保研"]

# Galgame
GAL_KEYWORDS = ["樱之诗", "樱之刻", "樱花", "萌放", "Rewrite", "eden", "Chigusa",
                "X-Keepers", "Update", "星空列车", "Dreamin", "Angel Beats",
                "summer pockets", "anime.zip", "HeavenBurnsRed"]

IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")


def classify(src: str, f: dict) -> tuple[str, str]:
    name = f["name"] or f"photo_{f['id']}{f['ext']}"
    low = name.lower()
    # 图片：Pictures 对话里的图片文件
    if src == "Pictures" and (f["ext"] in IMG_EXT or not f["name"]):
        return "图片", "来自 Pictures 的照片/截图"
    for k in OTHER_FORCE:
        if k.lower() in low:
            return "其他", f"关键词「{k}」（游戏/杂项，归其他）"
    for k in TOOL_KEYWORDS:
        if k.lower() in low:
            return "工具", f"关键词「{k}」"
    for k in STUDY_KEYWORDS:
        if k.lower() in low:
            return "学业", f"关键词「{k}」"
    for k in GAL_KEYWORDS:
        if k.lower() in low:
            return "Galgame", f"关键词「{k}」"
    if src == "Pictures":
        return "图片", "来自 Pictures（CG/相册压缩包）"
    return "其他", "未识别关键词，归其他"


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n/1:.0f} {unit}" if unit == "GB" else f"{n:.1f} {unit}"
        n /= 1024.0
    return str(n)


def fmt_size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n/1024**3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n/1024**2:.1f} MB"
    if n >= 1024:
        return f"{n/1024:.0f} KB"
    return f"{n} B"


def main():
    inv = json.loads((ROOT / "state/consolidate/inventory.json").read_text(encoding="utf-8"))
    sources = inv["sources"]

    rows = []          # 每个文件一行（含重复标记）
    seen = {}          # (name,size) -> (src, msg_id, topic)
    dup_saved = 0
    dup_bytes = 0
    for src in SOURCE_ORDER:
        e = sources.get(src) or {}
        for f in e.get("files", []):
            name = f["name"] or f"photo_{f['id']}{f['ext']}"
            key = (name, f["size"])
            topic, reason = classify(src, f)
            rec = {"src": src, "id": f["id"], "name": name, "size": f["size"],
                   "mime": f["mime"], "topic": topic, "reason": reason,
                   "dup": False, "dup_of": None}
            if key in seen:
                first = seen[key]
                rec["dup"] = True
                rec["topic"] = first[2]          # 跟着第一次见到的归类走
                rec["dup_of"] = first[0]
                dup_saved += 1
                dup_bytes += f["size"]
            else:
                seen[key] = (src, f["id"], topic)
            rows.append(rec)

    plan = {"topics": {}, "unique": 0, "raw": len(rows),
            "dup_saved": dup_saved, "dup_bytes": dup_bytes}
    for r in rows:
        if r["dup"]:
            continue
        plan["unique"] += 1
        plan["topics"].setdefault(r["topic"], []).append(
            {"src": r["src"], "id": r["id"], "name": r["name"], "size": r["size"]}
        )
    (ROOT / "state/consolidate/plan.json").write_text(
        json.dumps({"plan": plan, "rows": rows}, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---------------- 映射表 markdown ----------------
    L = []
    L.append("# 整合映射 2026-11-20\n")
    L.append("把散在各对话里的自建文件**复制**进 `tgshelf` 桶（chat_id 4451716465），"
             "按话题归类。**只复制：原消息不删、不改、不转发给任何人。**\n")
    L.append("| 项目 | 值 |")
    L.append("|---|---|")
    L.append(f"| 盘点时间 | 2026-11-20 |")
    L.append(f"| 扫描到的文件消息 | {len(rows)} 条 |")
    L.append(f"| 去重后待复制 | **{plan['unique']}** 条 |")
    L.append(f"| 去重省下 | {dup_saved} 条（{fmt_size(dup_bytes)}） |")
    L.append("")
    L.append("去重键 = `(文件名, 字节数)`；重复的只复制**第一次见到**的那一份，"
             "优先级按对话顺序：Work in class → Galgame → 💾 → Pictures → Some tools → hh → 文档。\n")

    L.append("## 一、话题")
    L.append("")
    L.append("| 话题 | 说明 |")
    L.append("|---|---|")
    tips = {
        "学业": "毕设/课程/文档（Work in class、文档）",
        "Galgame": "Galgame 本体分卷与补丁",
        "工具": "安装包、脚本工具、apk",
        "图片": "Pictures 里的照片与 CG 包",
        "其他": "游戏本体、未识别杂项",
    }
    for t in ["学业", "Galgame", "工具", "图片", "其他"]:
        n = len(plan["topics"].get(t, []))
        L.append(f"| {t} | {tips.get(t,'')}，{n} 个文件 |")
    L.append("")

    L.append("## 二、归类规则（按顺序匹配，先命中先归）")
    L.append("")
    L.append("1. `Pictures` 里的 `.jpg/.png`/无文件名照片 → **图片**")
    L.append("2. 强制 **其他**：" + "、".join(f"`{k}`" for k in OTHER_FORCE))
    L.append("3. 含工具词 → **工具**：" + "、".join(f"`{k}`" for k in TOOL_KEYWORDS))
    L.append("4. 含学业词 → **学业**：" + "、".join(f"`{k}`" for k in STUDY_KEYWORDS))
    L.append("5. 含 Galgame 词 → **Galgame**：" + "、".join(f"`{k}`" for k in GAL_KEYWORDS))
    L.append("6. `Pictures` 其余压缩包 → **图片**；剩下全部 → **其他**")
    L.append("")

    L.append("## 三、映射表")
    L.append("")
    order = {t: i for i, t in enumerate(["学业", "Galgame", "工具", "图片", "其他"])}
    rows_sorted = sorted(rows, key=lambda r: (order.get(r["topic"], 9), r["size"] * -1, r["name"]))
    cur = None
    for r in rows_sorted:
        if r["topic"] != cur:
            cur = r["topic"]
            n_uniq = sum(1 for x in rows if x["topic"] == cur and not x["dup"])
            n_all = sum(1 for x in rows if x["topic"] == cur)
            L.append(f"### {cur}（唯一 {n_uniq} / 共扫到 {n_all}）")
            L.append("")
            L.append("| 文件名 | 大小 | 来源对话 | 归类依据 | 备注 |")
            L.append("|---|---|---|---|---|")
        note = ""
        if r["dup"]:
            note = f"重复，已在 {r['dup_of']} 保存"
        L.append(f"| `{r['name']}` | {fmt_size(r['size'])} | {r['src']} | {r['reason']} | {note} |")
        if r is rows_sorted[-1]:
            L.append("")

    L.append("## 四、未纳入")
    L.append("")
    L.append("- **订阅频道**（黄油仓库 / 里番 黄油聚集地 / 黄油中心 / 淫叔馆 / 黄油分享，共 1263 个文件）"
             "不是他的存储，整批跳过。")
    L.append("- `OtherGames`：对话为空，跳过。")
    L.append("")
    (ROOT / "docs/整合映射-20261120.md").write_text("\n".join(L) + "\n", encoding="utf-8")

    # 控制台摘要
    print(f"raw={plan['raw']} unique={plan['unique']} dup_saved={dup_saved} "
          f"dup_bytes={fmt_size(dup_bytes)}")
    for t in ["学业", "Galgame", "工具", "图片", "其他"]:
        g = plan["topics"].get(t, [])
        print(f"  {t:<9} {len(g):>3} 个  {fmt_size(sum(x['size'] for x in g))}")
    print("doc:", ROOT / "docs/整合映射-20261120.md")


main()
