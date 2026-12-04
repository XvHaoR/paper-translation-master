# 論文翻譯大師 · Zotero 外掛

[简体中文](../../README.md) · [繁體中文](zh-TW.md) · [English](en.md) · [日本語](ja.md) · [Español](es.md) · [Français](fr.md) · [Deutsch](de.md)

在 Zotero 裡並排閱讀 PDF 原文和譯文。點選段落可回到 PDF 的對應位置。辨識結果可以編輯，例如把放錯的圖說拖回圖下。只記得論文內容時，可以用中文描述搜尋已建立索引的文獻。

外掛介面支援簡體中文、繁體中文、英文、日文、西班牙文、法文與德文。預設跟隨 Zotero，也可在「設定 → 閱讀外觀 → 介面語言」選擇，重新啟動 Zotero 後生效。[連線 Codex MCP 與審閱修改](../CODEX_MCP.md)

## 安裝 0.8.5

1. 下載適用於 Zotero 7–10 的完整套件。Windows 使用 x64 版，Mac 使用 Apple 晶片版，系統須為 macOS 14 或以上。[Windows x64](https://github.com/XvHaoR/paper-translation-master/releases/download/v0.8.5/paper-translation-master-windows-x64-0.8.5.zip) · [macOS arm64](https://github.com/XvHaoR/paper-translation-master/releases/download/v0.8.5/paper-translation-master-macos-arm64-0.8.5.zip)
2. 結束 Zotero，把 ZIP 解壓縮到要長期保留的資料夾。Windows 執行 `Install.cmd`，macOS 執行 `Install.command`。升級時也要執行新版安裝指令碼。
3. 開啟 Zotero，選「工具 → 外掛程式」，從齒輪選單選擇「從檔案安裝」，安裝同一資料夾中的 XPI，再重新啟動。
4. 外掛介面會跟隨 Zotero 的語言。要讓論文也翻譯成繁體中文，另外在外掛設定的「譯文目標語言」填入 `zh-TW`。

Windows 與 macOS 版的飛槳雲端 OCR 皆使用 PaddleOCR-VL 1.8，可沿用已儲存的 AI Studio Access Token。

## 辨識、翻譯與對照閱讀

- 有文字圖層的 PDF 可直接在本機解析。掃描版 PDF 可用本機 OCR、飛槳雲端 OCR、MinerU 官方雲端或自行部署的 MinerU。選擇雲端辨識時，PDF 會上傳到該服務。[本機 OCR 安裝與硬體需求（簡體中文）](../INSTALLATION.md)
- 在「翻譯服務」設定相容的 API 位址、模型名稱和金鑰。採樣溫度可留空。Windows 使用系統代理時，翻譯服務會讀取目前的代理設定。
- 在文獻上按右鍵，選「論文翻譯大師」即可辨識或翻譯單篇。要處理多篇時，從文獻清單上方開啟批次視窗並勾選文獻。
- 在 PDF 閱讀器選「對照」，即可切換「逐段雙語」與「僅譯文」。與 PDF 文字對齊的原文標記可存成 Zotero 原生註釋。譯文上的標記則儲存在譯文。
- 「按內容找論文」可用中文線索搜尋已辨識的文章。完整套件內含離線語意搜尋模型。[圖文操作教學（簡體中文截圖）](../TUTORIAL.md)
