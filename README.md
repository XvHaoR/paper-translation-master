# 论文翻译大师 · Paper Translation Master

简体中文 · [繁體中文](docs/languages/zh-TW.md) · [English](docs/languages/en.md) · [日本語](docs/languages/ja.md) · [Español](docs/languages/es.md) · [Français](docs/languages/fr.md) · [Deutsch](docs/languages/de.md)

在 Zotero 里并排读论文原文和译文。选中段落可以回到 PDF，发现图注错位可以移回图下，记不清论文标题时可以用中文描述找回读过的段落。识别结果与译文保存为 Zotero 附件，下次打开可直接阅读。

**OCR 融合版 0.8.7 Beta 2 已开放测试。** 此分支提供本地 OCR、云端 OCR 和直接解析 PDF。新增伪代码识别、论文导航、专业术语表和结构化表格翻译。本地飞桨支持按页续跑。已有译文可在「更多 → 补译表格」中补译。

[Windows x64 测试包](https://github.com/XvHaoR/paper-translation-master/releases/download/v0.8.7-beta.2/PTM-087B2-Windows.zip) · [Apple 芯片 Mac 测试包](https://github.com/XvHaoR/paper-translation-master/releases/download/v0.8.7-beta.2/PTM-087B2-macOS-arm64.zip) · [测试说明与校验值](https://github.com/XvHaoR/paper-translation-master/releases/tag/v0.8.7-beta.2)

测试版需要手动安装。退出 Zotero，完整解压，运行 Windows 的 `Install.cmd` 或 Mac 的 `Install.command`，然后在 Zotero 中安装同目录的 XPI。请保留运行目录。自定义本地 OCR 环境的项目目录应指向新版 `runtime`，Python 路径沿用模型环境。Mac 完整包未在实机上验证。

[主分支](https://github.com/XvHaoR/paper-translation-master/tree/main)维护独立的本地解析版。两版使用相同的 Zotero 插件 ID，无法同时启用。切换前请保留原有完整包和快照。

**融合版当前推荐的稳定版本为 0.8.6。** 本次更新改进了上下文翻译和失败段落补译，增加了原文与译文查找。升级时请运行完整包内的安装脚本，并安装包内 XPI。已有识别结果可以继续使用。

本机 Codex MCP 支持查看已保存的解析结果和译文。Codex 提出的 OCR 文本、类型、条目标题或摘要修改，由你在 Zotero 中批准后保存。[Codex MCP 连接与审批](docs/CODEX_MCP.md)

插件界面支持简体中文、繁體中文、English、日本語、Español、Français 和 Deutsch。默认跟随 Zotero，也可在「设置 → 阅读外观」手动选择，重启后生效。译文目标语言在「文献处理」中单独设置。

翻译服务继续读取 Windows 当前代理设置。直连场景下，遇到连接重置等握手故障，可在发送翻译请求前尝试同一域名的其他地址。

| 平台 | 完整安装包 | 解压后运行 |
| --- | --- | --- |
| Windows 10／11 x64 | [下载 Windows 版](https://github.com/XvHaoR/paper-translation-master/releases/download/v0.8.6/paper-translation-master-windows-x64-0.8.6.zip) | `Install.cmd` |
| macOS 14 及以上，Apple 芯片（M 系列） | [下载 macOS 版](https://github.com/XvHaoR/paper-translation-master/releases/download/v0.8.6/paper-translation-master-macos-arm64-0.8.6.zip) | `Install.command` |

支持 Zotero 7–10。关闭 Zotero，把 ZIP 解压到长期保留的目录，运行上表中的安装文件。重新打开 Zotero，在「工具 → 插件 → 齿轮 → 从文件安装」选择同目录的 XPI。[图文使用教程](docs/TUTORIAL.md) · [macOS 安装说明](docs/MACOS.md) · [发布说明和 SHA-256 校验值](https://github.com/XvHaoR/paper-translation-master/releases/tag/v0.8.6)

![左侧为示例 PDF，右侧逐段显示识别原文和中文译文](docs/images/bilingual-reader.png)

## 0.8.6 更新亮点

- **按上下文翻译。** 模型可参考论文标题、摘要、章节和相邻段落。可在「翻译服务」中自定义专业术语与文风，调整思考模式，选择 Chat Completions 或 OpenAI Responses API。
- **自动补译。** 成功段落保留在缓存里。临时连接失败、空回复和公式标记异常等情况最多追加两轮补译，可能消耗额外接口额度。仍有失败时可以再次点「翻译」继续。
- **在论文里查找。** 在解析原文或译文中按 Ctrl+F（Mac 用 ⌘F）。逐段双语会同时查找原文与译文，仅译文模式只查找译文。用 Enter 和 Shift+Enter 前后跳转。
- **阅读操作更一致。** 对照和解析视图共用工具栏。超宽公式可以水平滚动，「复制 LaTeX」按钮留在右侧。改进了外文选区和 PDF 原文的匹配。
- **减少标签干扰。** 新结果通过附件元数据和 Zotero 原生关联保存。即使清理过旧的 `paperloom:` 标签，插件也会尝试找回能唯一对应到 PDF 的旧结果。[升级说明](docs/MIGRATION.md)

## 选择 PDF 处理方式

PaddleOCR-VL 1.8 的识别结果可根据编号图注和 PDF 位置恢复被拆开的组图，保留图注的 PDF 定位。Windows 本地 OCR 也适配 1.8，可另行配置原生 GPU 或 WSL 加速。[1.8 本地部署](docs/INSTALLATION.md#paddleocr-vl-18)

| 论文和设备 | 在设置中选择 | 准备工作 |
| --- | --- | --- |
| 能选中文字的 PDF | 直接解析 PDF | 完整包自带解析环境，离线可用 |
| 扫描件，本机运行模型 | 本地 OCR | 连接已安装的 PaddleOCR 或 RapidOCR；也可配置兼容的本机服务 |
| 扫描件，使用云端 | 飞桨云端 OCR 或 MinerU 官方云端 | 飞桨云端使用 PaddleOCR-VL 1.8。识别时会上传选中的 PDF。[飞桨令牌](https://aistudio.baidu.com/account/accessToken) · [MinerU 令牌](https://mineru.net/apiManage/token) |
| 自己运行了 MinerU | MinerU 自部署 | 填写服务地址，有鉴权时填写该服务的密钥 |

Windows 提供两种可选的本地引擎。PaddleOCR-VL GPU 安装器需要 NVIDIA 独显，至少 8 GB 显存，推荐 12 GB；RapidOCR 使用 CPU，建议至少 8 GB 内存和 5 GB 可用磁盘。Apple 芯片 Mac 可直接使用包内解析和离线检索，做本地 OCR 时需另接兼容的引擎或服务。[Windows GPU 安装器](https://github.com/XvHaoR/paper-translation-master/releases/download/local-ocr-v0.5.0-r1/paper-translation-master-setup-0.5.0-r1.exe) · [Windows CPU 安装器](https://github.com/XvHaoR/paper-translation-master/releases/download/local-ocr-v0.5.0-r1/paper-translation-master-rapidocr-setup-0.5.0-r1.exe) · [完整部署要求](docs/INSTALLATION.md)

## 0.8.6 可以做什么

- **读与批注**。在同一标签页切换原 PDF、对照和解析视图。逐段双语或仅译文按论文保存。能定位的外文原文选区可写成 Zotero 原生 PDF 高亮和批注；译文选区的批注留在译文中。
- **校正排版**。拖动识别块调整顺序，改正文、摘要、图注或表注的类型，删除多余子图。已有译文跟随顺序、删除和类别变化。改动文字后可以只补译受影响的段落。
- **后台识别和翻译**。右键一篇文献可直接识别、翻译全文和标题，或连续执行两项。批量窗口可勾选多篇。翻译使用自己配置的兼容接口，Temperature 留空时使用模型默认值。
- **按内容找论文**。识别后自动建索引。可以用中文输入记得的线索，查看候选论文、命中片段和原文位置。完整包附带多语种 CPU 检索模型，也支持嵌入 API。
- **管理本地 OCR**。默认方案设为「本地 OCR」后，工具栏提供预热与关闭。最后一篇任务完成后默认空闲 5 分钟释放模型，等待时间可调。已有结果仍可阅读、翻译和导出。
- **带走结果**。可导出 HTML、Markdown 和结构化 Excel 表格。识别为 LaTeX 的公式可以直接复制。

[分步图文教程](docs/TUTORIAL.md) · [识别方案与高级配置](docs/UNIFIED_EDITION.md) · [升级已有文库](docs/MIGRATION.md) · [更新记录](CHANGELOG.md)

批量窗口支持按添加时间排序和按处理状态筛选。设置分为「翻译服务」「文献处理」「阅读外观」和「Codex MCP」。

## 开发与许可

```bash
python -m pip install -e ".[dev,layout,semantic]"
npm ci --prefix tests/dom
python -m pytest tests/unit tests/integration -q
python packaging/build_release.py
```

原创代码采用 AGPL-3.0-or-later。第三方模型及依赖使用各自的许可证。[构建与发布](docs/RELEASING.md) · [许可证](LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)
