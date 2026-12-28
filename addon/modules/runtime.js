"use strict";
(() => {
  const PL = PaperLoom;
  PL.Runtime = {
    async descriptor(path) {
      const value = await IOUtils.readJSON(path);
      if (value.schema !== 1 || typeof value.projectRoot !== "string" || typeof value.pythonPath !== "string"
        || !PathUtils.isAbsolute(value.projectRoot) || !PathUtils.isAbsolute(value.pythonPath)
        || value.backend !== "local") throw new Error("解析安装信息不完整，请重新运行安装器修复");
      if (!await IOUtils.exists(PathUtils.join(value.projectRoot, "scripts", "zotero_service.py"))
        || !await IOUtils.exists(value.pythonPath)) throw new Error("解析引擎文件缺失，请重新运行安装器修复");
      return {...value, descriptor:path};
    },
    async installed() {
      if (!Zotero.isWin) return null;
      const base = Services.env.get("LOCALAPPDATA");
      if (!base) return null;
      const descriptor = PathUtils.join(base, PL.config.runtimeDirectory || "PaperTranslationMaster", "runtime.json");
      if (!await IOUtils.exists(descriptor)) return null;
      return this.descriptor(descriptor);
    },
    async resolve() {
      const installed = await this.installed();
      if (installed) return {...installed, pinned:true};
      const explicit = PL.pref("projectRoot", "");
      if (!explicit) return null;
      const releaseFile = PathUtils.join(explicit, "release.json");
      const release = await IOUtils.readJSON(releaseFile).catch(() => null);
      if (!release?.nativeOnly) throw new Error("请运行本版安装脚本并检测解析引擎，原有运行环境尚未升级");
      return {projectRoot:explicit, pythonPath:PL.pref("pythonPath", ""), backend:"local"};
    },
    async translationSettings() {
      // Read the same settings file as the service, even while it is stopped.
      const runtime = await this.resolve();
      if (!runtime) return null;
      const configured = runtime.environment?.PAPERBRIDGE_WORKSPACE || Services.env.get("PAPERBRIDGE_WORKSPACE");
      const workspace = configured
        ? (PathUtils.isAbsolute(configured) ? configured : PathUtils.join(runtime.projectRoot, configured))
        : PathUtils.join(runtime.projectRoot, "workspace");
      const path = PathUtils.join(workspace, "settings.json");
      return await IOUtils.exists(path) ? IOUtils.readJSON(path) : null;
    },
    translationProfile(config) {
      // An older settings file is fine. Only a live service must report this
      // capability, so an old engine cannot silently ignore the checkbox.
      if (typeof config?.llm_context_enabled !== "boolean") {
        throw new Error("当前解析服务版本较旧，不支持全文上下文增强。请重启本地服务，若仍提示请用新版安装包更新引擎。已有译文可离线查看。");
      }
      // Match the complete server profile, including its opaque configuration
      // digest. Only a 0.4.6 service without this field uses mode-only caching.
      if (typeof config.translation_profile === "string" && config.translation_profile) {
        return config.translation_profile;
      }
      if (config.translation_profile !== undefined || config.llm_protocol !== undefined || config.llm_prompt !== undefined) {
        throw new Error("翻译服务没有返回有效的配置标识，请重启本地服务。已有译文可离线查看。");
      }
      return config.llm_context_enabled ? "context-v1" : "basic-v1";
    },
  };
})();
