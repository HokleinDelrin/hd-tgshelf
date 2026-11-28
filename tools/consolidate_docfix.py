# -*- coding: utf-8 -*-
"""把 docs/整合映射-20261120.md 的「五、执行与验收」及之后重写成正确文本。

原因：上一版用 PowerShell here-string 追加，反引号被当转义符吃掉，正文坏掉。
这里用纯 Python 重写，不经过 shell 转义。
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
DOC = ROOT / "docs" / "整合映射-20261120.md"

text = DOC.read_text(encoding="utf-8")
marker = "## 五、执行与验收"
head = text.split(marker)[0].rstrip() + "\n"

v = json.loads((ROOT / "state/consolidate/verify.json").read_text(encoding="utf-8"))
per = v["per_topic"]
total_files = sum(x["files"] for x in per.values())
v["forwarded_total"] = total_files
log = json.loads((ROOT / "state/consolidate/copy_log.json").read_text(encoding="utf-8"))
fwd = sum(x for t in log["topics"].values() for x in t.values())

tail = f"""
## 五、执行与验收（2026-11-20 实测）

| 项目 | 结果 |
|---|---|
| 建话题 | `学业=11`、`Galgame=12`、`工具=13`、`图片=14`；`其他` 撞名，复用已有话题 `id=5` |
| 复制方式 | `ForwardMessagesRequest(drop_author=True, top_msg_id=<话题>)` —— 服务端引用同一个 `file_id`，不下载、不再上传 |
| 批次 | 11 批（每批 ≤50 条，批间 sleep 1 s），耗时 22.3 s |
| 复制条数 | **{fwd} / 149 成功，失败 0** |
| 桶内文件数 | **{v['forwarded_total']}** —— 学业 {per['学业']['files']} / Galgame {per['Galgame']['files']} / 工具 {per['工具']['files']} / 图片 {per['图片']['files']} / 其他 {per['其他']['files']} |
| 桶消息总数 | {v['bucket_total']} = {v['forwarded_total']} 文件 + 4 条建话题系统消息 + 原有 5 条 |
| 去重 | 21 条 / 15.62 GB 没有重复复制 |
| 原对话消息数 | 复制前后各读一次 `get_messages(limit=0).total`，7 个对话全部一致：`48 / 46 / 36 / 23 / 17 / 8 / 4` —— 未删未改任何消息 |
| 只读约束 | 未删、未编辑、未转发给任何真人；未碰 5 个订阅频道（1263 文件）；未改 `cold-vault`；未 commit / push |

### 为什么不给正式 sha256 抽样

转发是服务端对同一个 `file_id` 的引用，字节本身没有发生复制过程；而本机到 Telegram
单连接只有 **97 KB/s**（6 连接并发 320 KB/s），拉一个 >1 GB 样本要 30–55 分钟。
按操作者指示跳过整轮抽样，改用「原对话消息数不变 + 桶内分话题文件计数 + 名称/大小逐条比对」验收。

诊断阶段确实实拉过的传输证据（非正式抽样，仅证明桶内文件可下载且大小与元数据一致）：

| 文件 | 期望大小 | 实拉大小 | 结论 |
|---|---|---|---|
| `ONScripter.apk`（工具, msg 144） | 2,192,625 B | 2,192,625 B | 一致（走 `tgshelf.py get --topic 13`，93 KB/s） |
| `1.剧情-Vol.0(序章).zip`（其他, msg 161） | 9,470,493 B | 9,470,493 B | 一致；`doc_id 6167800288070603891` / `dc_id 5` |

## 六、遗留问题（下轮处理，本轮不动）

1. **两套话题命名并存**：老话题 `照片(2) / 文档(3) / 安装包(4)` 与新话题 `图片(14) / 学业(11) / 工具(13) / Galgame(12)` 语义重叠；
   `其他` 撞名，直接复用了老 `id=5`。下轮二选一：① 把老三个改名并入新体系；② 清空后删除老三个。**现在不动。**
2. 老话题 `照片 / 文档 / 安装包` 目前各 0 个文件；`General(1)` 保留未动。
3. 同名不同大小：`garbro和asseststudio.zip` 在 💾 是 26,288,752 B（原本两份同大小，已去重为 1 份），
   在 Some tools 是 63,741,561 B —— 按 `(名称, 大小)` 判为两个不同文件，**两份都复制了**，需人工确认要哪份。
4. 未命中任何关键词、归入「其他」的：`1.剧情-Vol.0(序章).zip`（9.4 MB），是否属于某个游戏的故事包待确认。
5. 线路慢（单连接 97 KB/s）。以后从桶里取大文件建议多连接分段（`open_extra_clients`，10 连接实测 320 KB/s 量级）。
"""

DOC.write_text(head + tail, encoding="utf-8")
print("rewritten:", DOC)
print("lines:", len(DOC.read_text(encoding='utf-8').splitlines()))
