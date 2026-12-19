---
name: chat-screenshot-ocr
description: "Transcribe long chat screenshots (tested on WeChat dark mode, 1080×20000 px JPGs, 7 images = 680 messages) into one merged Markdown + JSON transcript with speaker, inherited timestamp, quoted replies, translations, image/video placeholders and a 撤回 system notice. Ships a reusable Python pipeline: wallpaper-resistant bubble/time-pill/image-region geometry detection, RapidOCR line-cleanup (fixes phantom characters from overlapping OCR boxes), overlap dedupe across scroll captures, and validation checks. Use when the user gives a folder of chat screenshots and asks for speaker/time/content text extraction, or asks to repair/extend such an OCR pipeline."
whenToUse: A folder of long phone chat screenshots (WeChat/QQ-like, usually dark theme) must be converted to readable text (Markdown + JSON) with speakers and times; or an existing screenshot-to-chat pipeline produces wrong speakers, duplicated messages, missing bubbles/timestamps, or garbage OCR characters at line breaks.
---

# 聊天截图 → Markdown + JSON（长截图 OCR 流水线）

本 skill 来自一次真实任务：`D:\分析与自我分析` 下 7 张 1080×~20500 px 的微信深色主题长截图，
联系人“张子奥”，最终得到 **680 条**记录（673 文本 / 6 图片或视频占位 / 1 系统撤回），
**82 条引用**、**4 条微信翻译**，时间 14:34–20:40（2026-12-19）。下列所有数字/坐标都是实测，可用来校准新截图。

工具链在 `scripts/`（Python 3.12，Windows 实测）。**先跑脚本，不要重新手写一套。**

## 快速开始

```powershell
$py = "python"                      # 任意带 numpy + Pillow 的 Python 3.10+
$skill = "D:\分析与自我分析\skill"

# 1) 安装 RapidOCR 到本地目录（tsinghua 镜像可能没有这个包，脚本强制官方 PyPI）
powershell -File "$skill\scripts\install_rapidocr.ps1" -Python $py

# 2) 端到端（detect → ocr → assemble，首次约 8–12 分钟/7 张图）
& $py "$skill\scripts\chat_pipeline.py" `
  --img-dir "D:\分析与自我分析" --out-dir "D:\分析与自我分析" `
  --contact "张子奥" --alias "AAA电控张师傅=我" `
  --libs "$skill\.libs"

# 输出：聊天记录_张子奥_2026-12-19.md / .json
#      工作目录 <out-dir>\.chat_ocr_work\{layout.json, raw.json, validation.json}
```

只想改合并/引用规则时不要重跑 OCR：

```powershell
& $py "$skill\scripts\chat_pipeline.py" --img-dir ... --out-dir ... `
  --contact 张子奥 --alias "AAA电控张师傅=我" --libs ... --stages assemble
```

文件：

| 文件 | 作用 |
|---|---|
| `scripts/layout.py` | 掩膜、气泡/引用框、时间条、图片区域几何检测，主题参数 `THEME` |
| `scripts/ocr_lines.py` | RapidOCR 封装：逐行裁边重识别（关键去伪字符技巧）、plain OCR |
| `scripts/assemble.py` | 事件构建（引用/翻译/系统消息）、跨截图重叠去重、时间继承、md/json 写出与校验 |
| `scripts/chat_pipeline.py` | CLI 编排 + OCR 缓存 |
| `scripts/install_rapidocr.ps1` | 把 `rapidocr-onnxruntime` 装进 `<skill>\.libs` |
| `examples/sample_output.md` | 实际输出片段（引用、翻译、占位符样式） |

## 检测阶段（layout.py）

### 主题实测值（深色微信）
- 气泡填充：灰 `(44,44,44)`（对壁纸半透明的引用框会落在 31–41 区间）；绿 `(62,181,117)`
- 气泡文字：白 `(213,213,213)`；引用文字：灰 `(143,143,143)`；时间条文字同灰
- 时间条：x≈488–591（中心 540），高≈50；单行气泡高≈99，引用框高≈60/110，绿气泡宽可到 x=166–905
- 头像在 x<122 / x>940；气泡检测取 x∈[122,940]
- 壁纸：纯黑底 + 巨大灰字（亮度≈102），这是最大的干扰源

### 关键算法
1. **掩膜 + 腐蚀**：`build_mask()` 选“低饱和且亮度 22–72”或绿色；再要求 `(2k+1)²` 窗口全部为掩膜（k=5，积分图 O(1)）。
   这一步专门去掉壁纸大字的抗锯齿细边（它们会穿过 22–72 的灰度区间）。
2. **竖条法**：每列取长度 ≥24 的连续 True 段 → 相邻列且**长度相近**的段 union → 窄高组件即气泡左右边条。
   同 y 范围（±8px）的边条聚成一簇，取 `min x0 / max x1` 即气泡矩形。最后丢弃被更大矩形覆盖 ≥55% 的碎片。
3. **时间条单独检测**（`detect_times`）：时间条太矮，k=5 腐蚀后边条只剩 1–2 px，会全部漏掉。
   改用 k=2、x∈[420,660]、bbox 宽 70–130 高 28–80、中心 540±35、填充占比>0.25。
4. **图片/视频区域**（`find_image_regions`，在 OCR 之后调用）：先按已检出气泡/时间条把行标为 covered（上下扩 14px）；
   未覆盖行里统计“内容像素”（饱和色 或 亮度>140 或 18–78 低饱和），行内容像素 >60（`image_row_min`）才算图片行；
   连续成带（高≥80）；带内取密度 >30% 高度的最大连续列簇作为 x 范围；水平中心>540 → 右侧（outgoing），否则左侧。
   相邻影像带若被小气泡覆盖的缺口≤120px 会被合并；图片间的背景缺口（未被 covered）不合并，因此能切开上下叠放的多张图。
   视频时长从右下角 170×75 区域 OCR 出 `\d{1,2}:\d{2}` 判断。
   **为什么必须在 OCR 后重新检测**：截图内部若出现大块深灰 UI 面板，气泡检测可能把它当成一个“空气泡”（OCR 无文字而被丢弃），
   但其矩形仍会遮蔽图片行 → 图片被漏检；改用 OCR 后保留下来的气泡作为 covered 才能检出这种图片。
5. 调试：`--debug` 写 `debug_*.png`（红=气泡/引用，青=时间条，绿=图片区域）。多花 1 分钟看叠加图，能省很多返工。
6. 同一行多个独立元素（如气泡 + 悬浮的 `1 new messages` 胶囊）会先被竖条法合成一个宽框，
   再由 `_split_by_inner_gap()` 按原始掩膜的纵向低填充断口拆开；正常气泡（含引用图片框）内部不会出现这种断口。

### 踩过的坑
- **壁纸伪影**：不腐蚀时，壁纸大字的抗锯齿边缘会在每条笔画轮廓上产生薄条，被误当气泡边，输出成百上千个细长假框。
- **union 条件太松**：只按“重叠≥55%”合并竖段时，气泡左边条（长）会和气泡顶部留白带（短）合并，整个气泡变成超宽组件被过滤，
  表现为“气泡几乎全没检出，只剩文字行底部的碎片”。必须加长度相似：`|l1-l2| <= max(10, 25% * max)`。
- **气泡内部假框**：多行气泡的行间隙、字间留白会形成短条，聚成看似合法的矩形；用包含面积过滤（≥55%）才干净，不能只靠尺寸阈值。
- **同一行悬浮 UI 与气泡合并**：滚动等待时出现的 “1 new messages” 胶囊与气泡同高，其竖条会和气泡边条聚成一簇，
  得到把两者都包进来的超宽矩形，OCR 会在行尾多读一个 `1`（如 `还让他分析了一下1`）。
  `detect_bubbles()` 在 containment 过滤后调用 `_split_by_inner_gap()`：用原始掩膜逐列算填充覆盖率，
  在矩形内部找覆盖率 <5% 且宽度 ≥24px 的纵向断口并切开；拆出的右侧非绿盒子（x0>300）在 assemble 中按 UI 丢弃。
  引用图片的引用框里缩略图上下仍有填充，不会触发该拆分。
- **窄气泡**：最小宽度设 90 会漏掉只有“？”的绿气泡（宽约 80）。把下限降到 50。
- **底部输入栏**：截图常把微信输入栏一起截进来（`Hold to convert to text`，灰色大圆角条），会被当成气泡/图片。
  气泡满足 `y0 > H-235` 丢弃；图片区域满足 `y1 > H-250 且 宽/高 > 3` 丢弃；OCR 文本为空的也丢。
- **时间条不是能被气泡检测捡到的**：必须独立检测；曾出现 14:57、15:03、17:20、20:35 等被漏，用“未覆盖内容扫描”才发现。
- **暗色截图里的“气泡”**：截图图片内部深灰面板可能被当成大气泡，若 OCR 为空会被丢弃，但旧流程里它已覆盖行 → 图片漏检；
  新流程在 OCR 后用有效气泡重算图片区域，并合并被小气泡（如误读出的单字“配”）隔开的同一张图片带。
- **连续叠放的图片**：一张截图里连续发多张图时，每张之间的背景缺口很窄（可能只有 20–30 行，且偶有 1–2 行亮像素）。
  当前用行内容阈值+覆盖缺口合并来切分，效果比旧版好但仍可能把 2 张以上相邻贴图合并成 1 个 `[图片]`（本数据 4 张表情被表示成 2 个），
  需要精确到每张时可增加“头像锚点”切分或人工核对。
- **长图内存**：`Image.MAX_IMAGE_PIXELS = None`；整图 `np.asarray` 约 60 MB，可接受。

## 说话人与引用（assemble.build_events）

- **说话人只看颜色**：`is_green()` 的绿色占比>0.2 → 手机主人（“我”/右侧）；否则左侧联系人。
  **不要用 x0 判断**：流出方向的长绿气泡也从 x≈166 开始（和左侧气泡同 x0）；也不要用 x1≈905 判断（引用框同样到 904）。
- **引用框识别**：不是绿色的盒子里，文本以已知说话人标签开头（冒号可能被 OCR 丢掉）→ 引用框。
  标签映射：`张子奥→张子奥`，`AAA电控张师傅→我`（本人的微信昵称）。用 `--alias "AAA电控张师傅=我"` 传入。
  **坑**：引用标签集合只能放“会出现在引用框里的显示名”（联系人名 + 本人昵称别名），不要把规范名“我”放进去；
  冒号可丢时若标签含单字“我”，任何以“我觉得…”开头的普通消息都会被误当引用框，整条消息消失（打包脚本已用 `quote_keys` 排除）。
  冒号缺失时只对长度≥2 的标签做裸匹配。
- **引用归属**：引用框是上一条消息的引用面板。实测 100+ 个引用框到上一条气泡的垂直间隙都≈20–22px，
  到下一条气泡≈40–43px（图片中间件同理），所以**一律挂到前一条消息**。
  不要按“x0 较小就挂给下面的左侧气泡”判断（多数 x0=177 的长引用框其实属于上面的长绿气泡）。
  曾因此把十几条引用错挂、连带把引用文本误当普通消息重复输出。极少数语义错位（本数据里“日本”那条）属于原 UI/引用内容本身的歧义，保持结构一致即可。
- 引用文本合并成一行（保留发言人间隔规范），中文之间空格去掉；系统消息要在引用识别之前判断。
- **引用图片**：引用框里只有 `<姓名>：` + 图片缩略图时 OCR 内容为空，`parse_quote()` 会在内容为空时填 `[图片]`
  （否则 JSON 里出现空引用）。引用框元素若 OCR 没认出标签（非绿、x0>300 的灰盒），会被当作 UI/未知卡片丢弃而不是幽灵消息。
- **悬浮 UI**：拆出的 `1 new messages` 胶囊等非绿、x0>300 的盒子在 `build_events()` 里直接跳过；真实左侧气泡 x0≈174。

## OCR（ocr_lines.py + 选型）

- **不要用 Tesseract 做这类截图**（本机 5.5）：`chi_sim+eng` 组合对白字/黑底的识别直接崩坏（“你送外卖去了?” → “(RIAA I?”）；
  只用 `chi_sim` 也常错（“你大外卖去了”“纯铝铝风”“你还是筷不了”）；psm 6/7/8/13 都试过。RapidOCR 识别同一批裁剪基本全对。
- 安装：`pip install --target <dir> -i https://pypi.org/simple rapidocr-onnxruntime`（本环境默认 tsinghua 镜像没有该包）。
  它会自带 numpy/Pillow，放进 `--target` 后通过 `--libs` 把该目录插到 `sys.path` 前面；实测可用（numpy 2.5.5 / Pillow 13）。
- **行重叠导致的“幽灵字符”**（最重要的一坑）：
  RapidOCR 的检测框有时会把同一视觉行拆成两个**重叠**框（第二个框从第一个框最后一个字开始），
  整框识别时框尾多含了下一个字的一部分 → 行尾多出“京/手/女/亻/其/E”等字符；或同一行开头出现重复字。
  症状例：`香港正好有个正当理由，京` + `就是办卡`；`这次放假了，其` + `其实我想和你一起出`。
  **修复办法（已实现）**：整气泡 det+rec → 按 y 中心（<20px）分视觉行 → 行内按 x 排序，
  把前一个框的右边界裁到下一个框的 x0-1 → 对裁过的框用 `use_det=False, use_cls=False, use_rec=True` 重识别
  （得分不低于原分×0.9 且长度不过短才采用）→ 同一行各框按“后缀=前缀”最多 4 字去重后拼接。
  裁剪必须用气泡矩形外扩 8px 后的图内坐标，重识别裁剪再 +1px。
- 多行气泡的换行保留在内容里（`\n`）；行内被拆的片段按上述方法合并成一行。
- 译文：`Translated by Weixin` 命中后剥掉标记挂到上一条；无标记的英文框用启发式（灰盒、紧跟中文消息 <260px、ASCII 占比高、≥15 字符且含空格）。
  **必须排除文件卡片**（`.zip/.apk`、`MB`、`Not downloaded`），否则 `apks.zip 602.7MB Not downloaded` 会被当译文吞掉。
- 系统消息：`“张子奥” recalled a message` 的 OCR 常丢空格（`recalleda message`），检查前先去掉空格/换行再匹配；
  输出成独立 system 事件，`speaker=null`。
- 控制标记：聊天里曾出现字面量 `[SILENT_never_used_<32位hex>>`，OCR 会把下划线吞掉并拆到多行（`[SILENTnever`）；
  `fix_control_tags()` 按已知 hex 重建（当前实现针对本次数据里的 hex 字符串，换数据时按需泛化）。
- 一个气泡 OCR 结果为空直接丢（如输入栏被识别出的空气泡）。
- 性能：7 张图约 900 个气泡裁剪，RapidOCR CPU 端到端约 8–12 分钟；`raw.json` 每张图增量缓存，
  调整合并/引用/输出逻辑时只跑 `--stages assemble`（秒级）。
- 缓存失效：`cache_meta.json` 记录每张图的 `size + mtime_ns + 版本号 v`（当前 v=2），截图被同名覆盖或检测逻辑升级会自动重跑 OCR；
  旧版本工作目录没有 `cache_meta.json`（或版本号不同）时会当作未命中重算一次。

## 跨截图合并（assemble.merge_events）

- 文件名含时间（`Screenshot_2026-12-19-21-24-57-28.jpg`），按**文件名排序**而非 mtime（复制后 mtime 全相同）。
- 用户滚动截图存在重叠：本数据 6 个相邻边界分别重叠 2/3/3/2/1/1 条消息。用“前图后缀 k 条 vs 后图前缀 k 条”模糊匹配
  （归一化去空白标点，`difflib` 比率，阈值 0.72；文本说话人必须一致），k 从大到小试。
- **上一张最后一条消息经常被裁断**（例如只露出上半截气泡、文字停在半句）：最后一条的阈值降到 0.55，并允许前缀关系，
  否则会匹配失败（本数据 4→5 边界曾报 overlap 0）。匹配成功后用后一张的完整版本**替换**前一张对应的消息（保留前图坐标），
  再丢掉后一张被匹配的前缀以及它们之前的时间条。
- 合并后校验：不得有空内容、相邻重复、时间倒退；标题 `###` 数 = 消息数 − 系统消息数。
  相邻重复只比较 `type=text` 的消息——连续发的不同图片都占位为 `[图片]`，不算重复（曾误报 105/369）。

## 时间

- 时间来自聊天气泡之间的时间分隔条（纯 `HH:MM`）。按事件顺序取“最近的已出现时间”赋给每条消息；合并时跨文件继承。
- 日期：优先用 `--date`，否则从第一张文件名正则取日期（`Screenshot_2026-12-19-...` → 2026-12-19）。
- 遇到时间变小视为跨零点，日期 +1 天（本数据未发生）。**注意**：若时间条出现“昨天 14:53 / 12月18日”等日期前缀，
  当前正则只取时刻；需要扩展 `assign_times()` 来解析日期词。
- 输出里每条消息都有完整 `YYYY-MM-DD HH:MM`；Markdown 里显示 `HH:MM` 并每天一个 `## 日期` 小节。

## 输出格式

JSON（`聊天记录_<contact>_<date>.json`）：

```json
{
  "metadata": { "title", "chat_type", "contact", "me", "date", "source_images", "image_count",
                "message_count", "time_range", "ocr_engine", "quote_aliases", "merge_overlaps", "notes" },
  "messages": [
    { "type": "text", "time": "2026-12-19 14:53", "speaker": "我",
      "content": "下雨了", "quote": {"speaker": "张子奥", "content": "哇不错呀"},
      "translation": "…（可选）", "source": {"image": "Screenshot_…jpg", "rect": [x0,x1,y0,y1]},
      "index": 1 }
  ]
}
```

- `type`: `text | image | system`；图片内容为 `[图片]` / `[视频 2:19]`（不 OCR 图片内部文字）。
- `quote.speaker_raw` 保留原昵称（如 AAA电控张师傅），`speaker` 为规范名。
- Markdown：每条 `### HH:MM · 发言人`；正文换行用两个空格硬换行；引用 `> 引用 张子奥：…`；译文 `> 译文：…`；
  系统消息 `> **系统消息**（HH:MM）：…`。

## 校验清单（必做）

1. `validation.json`：消息数、空内容、相邻重复、时间单调、引用/译文数；`--debug` 叠加图抽看 2–3 段。
2. 未覆盖内容扫描：把已检出的气泡/时间条标为 covered，看剩余高能量区域是否还有消息（本数据借此找回了漏检时间条与 6 条图片/视频）。
3. 边界抽查：候选重叠消息打印相似度与说话人；确认前一截图被裁断的消息被后图补全。
4. 抽查特殊条目：图片/视频、撤回系统消息、译文、引用（尤其 `AAA电控张师傅` 标签）。
5. 对 OCR 拿不准的行裁原图放大目检；RapidOCR 的 score 普遍 0.99+，score 不能代替目检。

## 适配其他截图/主题

- 主题颜色在 `layout.THEME`：`gray_lo/hi/sat`、`green`、`green_tol`、`x0/x1`、`time_x0/x1/time_center`；
  浅色主题需要改这些（气泡白底、文字黑、头像位置同理）。
- `--alias raw=canonical` 可重复传入；说话人规范名用 `--me` / `--contact`。
- 非 1080 宽：按比例缩 `x` 范围/阈值（坐标阈值是像素，不是比例）。
- 本工具链只验证过“深色微信、单聊、文件名 ISO 时间戳”的组合；群聊（多人左右分布）需要扩展说话人识别。
- 已知限制：引用归属按布局经验；OCR 仍有少量错字（如专有名词、口语词）；图片内部文字不识别；跨天时间条带日期词未解析；
  连续多张图片可能被合并成一个图片占位（本数据 4 张表情 → 2 个占位）。

## 安装为 DSH skill（可选）

把整个 `chat-screenshot-ocr` 目录复制或链接到 `%USERPROFILE%\.dsh\skills\` 即可被会话自动发现；
当前它留在 `D:\分析与自我分析\skill`，供本目录直接使用：

```powershell
Copy-Item -Recurse "D:\分析与自我分析\skill" "$env:USERPROFILE\.dsh\skills\chat-screenshot-ocr"
```
