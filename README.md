# chat-screenshot-ocr

把手机长聊天截图（微信深色主题实测：1080×~20500 px，7 张 → 680 条消息）转成一份合并的
Markdown + JSON 聊天记录，包含发言人、时间、引用、翻译、图片/视频占位与撤回系统消息。

完整经验与踩坑记录见 [SKILL.md](SKILL.md)；这里是快速上手。

## 目录

```
skill/
  SKILL.md                    经验总结 + 算法说明 + 校验清单
  README.md
  scripts/
    chat_pipeline.py          CLI：detect / ocr / assemble，带 OCR 缓存
    layout.py                 气泡、引用框、时间条、图片区域几何检测（THEME 可调）
    ocr_lines.py              RapidOCR 封装 + 逐行裁边重识别（去幽灵字符）
    assemble.py               事件构建、引用/译文/系统消息、重叠去重、时间、md/json、校验
    install_rapidocr.ps1      把 rapidocr-onnxruntime 装进 ..\.libs
    requirements.txt
  examples/
    sample_output.md          实际输出片段
```

## 安装依赖

```powershell
powershell -File scripts\install_rapidocr.ps1 -Python python
```

需要 Python 3.10+（含 numpy、Pillow；安装脚本会把 RapidOCR 及其依赖装到 `..\.libs`）。
Tesseract 不推荐用于本任务：本机 5.5 的 `chi_sim+eng` 对白字/黑底气泡识别崩坏，只用 `chi_sim` 仍常错。

## 运行

```powershell
python scripts\chat_pipeline.py `
  --img-dir "D:\分析与自我分析" --out-dir "D:\分析与自我分析" `
  --contact "张子奥" --alias "AAA电控张师傅=我" `
  --libs "D:\分析与自我分析\skill\.libs"
```

- 只重做合并/输出（秒级）：追加 `--stages assemble`
- 只重做检测：`--stages detect`；只重跑 OCR：`--stages ocr --force`
- 调试叠加图：`--debug`（写到 `<work-dir>/debug_*.png`，红=气泡/引用，青=时间条，绿=图片）
- 默认工作目录 `<out-dir>/.chat_ocr_work`，含 `layout.json`、`raw.json`、`cache_meta.json`、`validation.json`
- 输出：`<out-dir>/聊天记录_<contact>_<date>.md` 与 `.json`
- OCR 缓存按文件名 + 大小 + mtime 判定；截图同名覆盖更新会自动重跑该图，无需 `--force`
- 同一行的悬浮 UI（如 `1 new messages`）会按填充断口与气泡拆开，并在组装时丢弃
- 引用图片的引用框 OCR 无文字时，`quote.content` 记为 `[图片]`
- 相邻重复校验只比较文本消息（连续两张不同图片都显示 `[图片]` 不算重复）

## 适配

- 不同主题/分辨率：改 `layout.THEME`（颜色范围、x 范围、时间条中心）。
- 更多昵称映射：重复传 `--alias "原昵称=规范名"`。
- 当前只支持“深色、单聊、文件名含日期”的截图；群聊与带“昨天/日期”前缀的时间条需扩展。

## 本次任务结果（对照基准）

- 7 张截图，时间范围 2026-12-19 14:34 — 20:40
- 680 条消息：673 text / 6 image（含 1 个 2:19 视频）/ 1 system
- 82 条引用、4 条译文；6 个文件边界重叠 2/3/3/2/1/1 条
- 详细流程、坐标数值与踩坑见 SKILL.md
