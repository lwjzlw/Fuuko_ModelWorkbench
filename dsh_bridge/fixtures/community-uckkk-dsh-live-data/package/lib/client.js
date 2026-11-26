/**
 * dsh-live-data 浏览器端 bundle（单文件，经 __ModuleLoader__ 加载）。
 *
 * 提供「设置 → 实时数据」面板：配置 10 个工具的默认参数
 * （默认城市/股票代码/货币对/指数、金价单位、汇率基数、默认 IP/仓库）。
 *
 * 数据通道：
 *   - remote.liveData.getConfig() / updateConfig(patch)
 * 配置持久化在宿主 ~/.dsh/storages/live-data/config.json，改完工具立即生效。
 */

window.__ModuleLoader__.load({
  id: "dsh-live-data",
  factory: (require) => {
    var module = { exports: {} };
    var exports = module.exports;
    Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });

    const React = require("react");

    // ── 文案 ──────────────────────────────────────────────────────────
    const MESSAGES = {
      zh: {
        sectionLabel: "实时数据",
        title: "默认参数",
        hint: "这里设置的默认值会在调用工具时自动使用（不传参数即取这些值）。",
        city: "默认城市（天气）",
        stock: "默认股票代码（A股）",
        fxFrom: "默认基准货币（汇率）",
        fxTo: "默认目标货币",
        fxAmount: "汇率默认换算金额",
        index: "默认指数（大盘）",
        goldUnit: "金价重点单位",
        ip: "默认查询 IP",
        repo: "默认 GitHub 仓库",
        save: "已保存",
        loadFail: "读取配置失败：",
        saveFail: "保存失败：",
        reset: "恢复默认",
        loading: "加载中…",
        unitGram: "元/克（国内习惯）",
        unitOunce: "美元/盎司（国际）",
      },
      en: {
        sectionLabel: "Live Data",
        title: "Defaults",
        hint: "These defaults are used automatically when a tool is called without arguments.",
        city: "Default city (weather)",
        stock: "Default stock code (A-shares)",
        fxFrom: "Default base currency (FX)",
        fxTo: "Default target currency",
        fxAmount: "Default FX amount",
        index: "Default index",
        goldUnit: "Gold unit preference",
        ip: "Default IP to look up",
        repo: "Default GitHub repo",
        save: "Saved",
        loadFail: "Failed to load config: ",
        saveFail: "Failed to save: ",
        reset: "Reset to defaults",
        loading: "Loading…",
        unitGram: "CNY per gram",
        unitOunce: "USD per ounce",
      },
    };

    const INDEX_OPTIONS = ["上证", "深证", "创业板", "沪深300", "科创50"];

    // ── 样式 ─────────────────────────────────────────────────────────
    const CSS = [
      ".ld-set{display:flex;flex-direction:column;gap:14px;max-width:560px}",
      ".ld-set-head{display:flex;flex-direction:column;gap:4px}",
      ".ld-set-title{font-size:13px;font-weight:600;color:var(--dsw-alias-label-primary,inherit)}",
      ".ld-set-hint{font-size:11px;color:var(--dsw-alias-label-tertiary,inherit);line-height:1.5}",
      ".ld-set-row{display:flex;flex-direction:column;gap:6px}",
      ".ld-set-label{font-size:12px;font-weight:600;color:var(--dsw-alias-label-secondary,inherit)}",
      ".ld-set-input{background:var(--dsw-alias-bg-layer-3,transparent);color:var(--dsw-alias-label-primary,inherit);border:1px solid var(--dsw-alias-border-l1,transparent);border-radius:8px;padding:6px 9px;font-size:13px;width:100%;max-width:320px;box-sizing:border-box}",
      ".ld-set-input:focus{outline:none;border-color:var(--dsw-alias-border-l2,rgba(255,255,255,.24))}",
      ".ld-set-pair{display:flex;align-items:center;gap:8px;max-width:320px}",
      ".ld-set-pair .ld-set-input{max-width:none;flex:1}",
      ".ld-set-arrow{font-size:12px;color:var(--dsw-alias-label-tertiary,inherit)}",
      ".ld-set-status{font-size:11px;color:var(--dsw-alias-label-secondary,inherit);min-height:14px}",
      ".ld-set-status.err{color:#e5484d}",
      ".ld-set-actions{display:flex;gap:10px;align-items:center}",
      ".ld-set-btn{background:var(--dsw-alias-bg-layer-3,transparent);color:var(--dsw-alias-label-primary,inherit);border:1px solid var(--dsw-alias-border-l1,transparent);border-radius:8px;padding:5px 12px;font-size:12px;cursor:pointer}",
      ".ld-set-btn:hover{border-color:var(--dsw-alias-border-l2,rgba(255,255,255,.24))}",
    ];

    function adoptStyles() {
      const id = "dsh-live-data-styles";
      if (window.__ldStylesAdopted) return;
      window.__ldStylesAdopted = true;
      let style = document.getElementById(id);
      if (!style) {
        style = document.createElement("style");
        style.id = id;
        document.head.appendChild(style);
      }
      style.textContent = CSS.join("");
    }

    // ── RPC 线路校验器（与宿主 ./typert 清单对应）──────────────────────
    function fail(path, expected) { throw new Error(`[dsh-live-data] ${path}: expected ${expected}`); }
    function parseStr(v, path) { if (typeof v !== "string") fail(path, "string"); return v; }
    function parseNum(v, path) { if (typeof v !== "number" || !Number.isFinite(v)) fail(path, "number"); return v; }
    function parseConfig(v, path) {
      if (typeof v !== "object" || v === null || Array.isArray(v)) fail(path, "object");
      return {
        defaultCity: parseStr(v.defaultCity, path + ".defaultCity"),
        defaultStock: parseStr(v.defaultStock, path + ".defaultStock"),
        defaultFxFrom: parseStr(v.defaultFxFrom, path + ".defaultFxFrom"),
        defaultFxTo: parseStr(v.defaultFxTo, path + ".defaultFxTo"),
        fxBaseAmount: parseNum(v.fxBaseAmount, path + ".fxBaseAmount"),
        defaultIndex: parseStr(v.defaultIndex, path + ".defaultIndex"),
        goldUnit: parseStr(v.goldUnit, path + ".goldUnit"),
        defaultIp: parseStr(v.defaultIp, path + ".defaultIp"),
        defaultRepo: parseStr(v.defaultRepo, path + ".defaultRepo"),
      };
    }
    const resultCodec = { parse: (v) => {
      if (typeof v !== "object" || v === null || Array.isArray(v)) fail("result", "object");
      return { config: parseConfig(v.config, "result.config") };
    } };
    const patchCodec = { parse: (v) => {
      if (typeof v !== "object" || v === null || Array.isArray(v)) fail("patch", "object");
      return v;
    } };

    const CONTRIBUTION = {
      package: "dsh-live-data",
      descriptors: [
        {
          id: "dsh-live-data#liveData/getConfig", service: "liveData", namespace: "liveData", method: "getConfig",
          invocation: { kind: "direct" }, parameters: [],
          result: { mode: "strict", typeSymbol: "dsh-live-data#ConfigResult", schema: resultCodec },
        },
        {
          id: "dsh-live-data#liveData/updateConfig", service: "liveData", namespace: "liveData", method: "updateConfig",
          invocation: { kind: "direct" },
          parameters: [{ name: "patch", wire: "patch", source: "json", codec: { mode: "strict", typeSymbol: "dsh-live-data#ConfigPatch", schema: patchCodec } }],
          result: { mode: "strict", typeSymbol: "dsh-live-data#ConfigResult", schema: resultCodec },
        },
      ],
    };

    const H = React.createElement;

    function resolveLocale(v) {
      if (v === "zh" || v === "en") return v;
      return (navigator.language || "zh").toLowerCase().startsWith("zh") ? "zh" : "en";
    }
    function makeT(locale, fallback) {
      return (key) => {
        const dict = MESSAGES[locale] || MESSAGES[fallback || "zh"] || MESSAGES.zh;
        const v = dict[key];
        return v !== undefined ? v : key;
      };
    }

    // ── 设置面板 ─────────────────────────────────────────────────────
    function LiveDataSettings(props) {
      const api = props?.api;
      const t = props?.t || makeT(resolveLocale());
      const [cfg, setCfg] = React.useState(null);
      const [draft, setDraft] = React.useState({});
      const [msg, setMsg] = React.useState("");
      const [isErr, setIsErr] = React.useState(false);

      React.useEffect(() => {
        let alive = true;
        (async () => {
          try {
            const r = await api.load();
            if (!alive) return;
            setCfg(r.config);
            setDraft(r.config);
          } catch (e) {
            if (alive) { setMsg(t("loadFail") + String(e?.message ?? e)); setIsErr(true); }
          }
        })();
        return () => { alive = false; };
      }, []);

      const flash = (text, err) => {
        setMsg(text); setIsErr(!!err);
        setTimeout(() => { setMsg(""); setIsErr(false); }, 1600);
      };

      const save = async (patch) => {
        try {
          const r = await api.save(patch);
          setCfg(r.config);
          setDraft(r.config);
          flash(t("save"), false);
        } catch (e) {
          flash(t("saveFail") + String(e?.message ?? e), true);
        }
      };

      if (!cfg) return H("div", { className: "ld-set" }, H("div", { className: "ld-set-hint" }, t("loading")));

      // 文本/数字：本地草稿即时反馈，失焦或回车时写入
      const textRow = (label, key, type) => H("div", { className: "ld-set-row", key },
        H("label", { className: "ld-set-label" }, label),
        H("input", {
          className: "ld-set-input",
          type: type || "text",
          value: draft[key] ?? "",
          onChange: (e) => setDraft({ ...draft, [key]: type === "number" ? e.target.value : e.target.value }),
          onBlur: () => {
            const raw = draft[key];
            const next = type === "number" ? Number(raw) : String(raw ?? "").trim();
            if (type === "number" && (!Number.isFinite(next) || next <= 0)) { setDraft({ ...draft, [key]: cfg[key] }); return; }
            if (String(next) === String(cfg[key])) return;
            void save({ [key]: next });
          },
          onKeyDown: (e) => { if (e.key === "Enter") e.currentTarget.blur(); },
        }));

      const selectRow = (label, key, options) => H("div", { className: "ld-set-row", key },
        H("label", { className: "ld-set-label" }, label),
        H("select", {
          className: "ld-set-input",
          value: draft[key] ?? "",
          onChange: (e) => { setDraft({ ...draft, [key]: e.target.value }); void save({ [key]: e.target.value }); },
        }, options.map((o) => H("option", { key: o.value, value: o.value }, o.label))));

      const fxPairRow = () => H("div", { className: "ld-set-row", key: "fxpair" },
        H("label", { className: "ld-set-label" }, t("fxFrom") + " / " + t("fxTo")),
        H("div", { className: "ld-set-pair" },
          H("input", {
            className: "ld-set-input", value: draft.defaultFxFrom ?? "",
            onChange: (e) => setDraft({ ...draft, defaultFxFrom: e.target.value.toUpperCase() }),
            onBlur: () => { const v = String(draft.defaultFxFrom ?? "").trim().toUpperCase(); if (v && v !== cfg.defaultFxFrom) void save({ defaultFxFrom: v }); },
            onKeyDown: (e) => { if (e.key === "Enter") e.currentTarget.blur(); },
          }),
          H("span", { className: "ld-set-arrow" }, "→"),
          H("input", {
            className: "ld-set-input", value: draft.defaultFxTo ?? "",
            onChange: (e) => setDraft({ ...draft, defaultFxTo: e.target.value.toUpperCase() }),
            onBlur: () => { const v = String(draft.defaultFxTo ?? "").trim().toUpperCase(); if (v && v !== cfg.defaultFxTo) void save({ defaultFxTo: v }); },
            onKeyDown: (e) => { if (e.key === "Enter") e.currentTarget.blur(); },
          })));

      return H("div", { className: "ld-set" },
        H("div", { className: "ld-set-head" },
          H("div", { className: "ld-set-title" }, t("title")),
          H("div", { className: "ld-set-hint" }, t("hint"))),
        textRow(t("city"), "defaultCity"),
        textRow(t("stock"), "defaultStock"),
        fxPairRow(),
        textRow(t("fxAmount"), "fxBaseAmount", "number"),
        selectRow(t("index"), "defaultIndex", INDEX_OPTIONS.map((x) => ({ value: x, label: x }))),
        selectRow(t("goldUnit"), "goldUnit", [
          { value: "克", label: t("unitGram") },
          { value: "盎司", label: t("unitOunce") },
        ]),
        textRow(t("ip"), "defaultIp"),
        textRow(t("repo"), "defaultRepo"),
        H("div", { className: "ld-set-actions" },
          H("button", { className: "ld-set-btn", onClick: () => void save({
            defaultCity: "北京", defaultStock: "600519", defaultFxFrom: "USD", defaultFxTo: "CNY",
            fxBaseAmount: 100, defaultIndex: "上证", goldUnit: "克",
            defaultIp: "8.8.8.8", defaultRepo: "deepseek-ai/deepseek-harness",
          }) }, t("reset")),
          H("div", { className: "ld-set-status" + (isErr ? " err" : "") }, msg)));
    }

    // ── 插件主体 ─────────────────────────────────────────────────────
    const inject = ["remote", "slots", "locale"];

    async function apply(ctx) {
      try {
        adoptStyles();
        const remote = ctx.remote;
        if (remote === undefined || typeof remote.$mount !== "function") return;
        const unmount = await remote.$mount(CONTRIBUTION);
        ctx.effect(() => () => { unmount(); }, "live-data: remote contribution");

        const liveData = ctx.get("remote.liveData");
        if (liveData === undefined) return;

        const call = async (method, args) => {
          const result = await liveData[method](...(args ?? []));
          if (result === null || typeof result !== "object" || result.ok !== true) {
            throw new Error(result?.error?.message ?? "RPC failed");
          }
          return result.value;
        };
        const api = {
          load: () => call("getConfig"),
          save: (patch) => call("updateConfig", [patch]),
        };

        const currentLocale = () => {
          try {
            const snap = ctx.get("locale")?.getLocale?.();
            if (snap && typeof snap.active === "string") return snap.active;
          } catch { /* 回退系统语言 */ }
          return resolveLocale();
        };

        const slots = ctx.get("slots");
        if (slots === undefined || typeof slots.inject !== "function") return;

        // 设置区块：单实例，文案跟随宿主当前语言；locale/change 时重注册刷新。
        const section = { gen: 0, dispose: null };
        const registerSection = () => {
          const locale = MESSAGES[currentLocale()] ? currentLocale() : "zh";
          if (section.dispose !== null) { section.dispose(); section.dispose = null; }
          section.gen += 1;
          const gen = section.gen;
          slots.inject("settings.section", () => {
            if (section.gen !== gen) return;
            const dispose = slots.register({
              name: "settings.section",
              id: "live-data",
              order: 45,
              locale,
              label: MESSAGES[locale].sectionLabel,
              inject: () => ({ api, t: makeT(locale) }),
            }, LiveDataSettings);
            if (section.gen !== gen) { dispose(); return; }
            section.dispose = dispose;
            return () => {
              if (section.dispose === dispose) section.dispose = null;
              dispose();
            };
          });
        };
        registerSection();
        ctx.effect(() => ctx.on("locale/change", () => { registerSection(); }), "live-data: locale change re-register");

        return () => { if (section.dispose !== null) section.dispose(); };
      } catch (e) {
        console.log("[dsh-live-data] apply failed:", String(e));
      }
    }

    exports.apply = apply;
    exports.inject = inject;
    return module.exports;
  },
});
