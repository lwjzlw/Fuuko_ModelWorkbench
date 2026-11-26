import { defineTool } from "@deepseek-ai/dsh-tools";
import { readFileSync, writeFileSync, mkdirSync } from "node:fs";
import { join, dirname } from "node:path";
import { homedir } from "node:os";
import { TypertRemoteService } from "@deepseek-ai/dsh-typert-protocol";

// 实时数据聚合插件：把多个"只能靠联网拿到"的实时数据源合成一个插件，
// 一次安装即全部可用。每个工具有独立参数与返回结构，均为免密钥公开接口。
//
// 输出面向中文用户习惯：中文货币名、"100 外币 = X 人民币"报价、风力「级」、
// 涨跌额+涨跌幅、金额「万/亿」单位、时间「X 天前」、金价直接给「元/克」。
//
// 设置面板（设置 → 实时数据）：可配置各工具的默认参数（默认城市/股票/货币对/指数、
// 金价单位、汇率基数），配置持久化在 ~/.dsh/storages/live-data/config.json，
// 调用工具时不传参数即使用这些默认值。
//
// 数据源：open.er-api.com（汇率）、Open-Meteo（天气）、npm registry、
// GitHub API、清华 PyPI 镜像、B站 API、新浪行情（A股/指数/上金所金价/国际金）、api.ip.sb。
export const name = "实时数据";
export const inject = ["tools"];

// ── 配置（设置面板可改，持久化）────────────────────────────────────────
function dshHome() {
  const env = process.env.DSH_HOME;
  if (typeof env === "string" && env.trim().length > 0) return env.trim();
  return join(homedir(), ".dsh");
}
const CONFIG_DIR = () => join(dshHome(), "storages", "live-data");
const CONFIG_FILE = () => join(CONFIG_DIR(), "config.json");

const DEFAULT_CONFIG = {
  defaultCity: "北京",       // weather_live 默认城市
  defaultStock: "600519",    // stock_live 默认股票代码
  defaultFxFrom: "USD",      // fx_live 默认基准货币
  defaultFxTo: "CNY",        // fx_live 默认目标货币
  fxBaseAmount: 100,         // fx_live 默认换算金额
  defaultIndex: "上证",       // index_live 默认指数
  goldUnit: "克",            // gold_live 重点单位：克 | 盎司
  defaultIp: "8.8.8.8",      // ip_live 默认 IP
  defaultRepo: "deepseek-ai/deepseek-harness", // github_live 默认仓库
};

function readJson(path, fallback) {
  try {
    const raw = readFileSync(path, "utf8");
    if (!raw || !raw.trim()) return fallback;
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : fallback;
  } catch {
    return fallback;
  }
}
function writeJson(path, value) {
  try {
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, JSON.stringify(value, null, 2), "utf8");
    return true;
  } catch {
    return false;
  }
}
function loadConfig() {
  const saved = readJson(CONFIG_FILE(), {});
  const merged = { ...DEFAULT_CONFIG };
  for (const k of Object.keys(DEFAULT_CONFIG)) {
    const v = saved?.[k];
    if (typeof v === typeof DEFAULT_CONFIG[k] && v !== null) merged[k] = v;
  }
  return merged;
}

// ── 通用格式化（国内习惯）────────────────────────────────────────────
const CURRENCY_CN = {
  CNY: "人民币", USD: "美元", EUR: "欧元", JPY: "日元", HKD: "港币", GBP: "英镑",
  KRW: "韩元", AUD: "澳元", CAD: "加元", SGD: "新加坡元", THB: "泰铢", RUB: "卢布",
  CHF: "瑞士法郎", NZD: "新西兰元", MYR: "马来西亚林吉特", TWD: "新台币", MOP: "澳门元",
  INR: "印度卢比", VND: "越南盾", PHP: "菲律宾比索", IDR: "印尼盾",
};
const cnCur = (code) => (CURRENCY_CN[code] ? `${CURRENCY_CN[code]}（${code}）` : code);

/** 千分位：220296 → 220,296 */
const thousands = (n) => Number(n).toLocaleString("en-US");

/** 中文数量单位：105440696 → 1.05亿；12345 → 1.23万 */
function cnCount(n) {
  const v = Number(n);
  if (!Number.isFinite(v)) return String(n);
  if (Math.abs(v) >= 1e8) return (v / 1e8).toFixed(2).replace(/\.?0+$/, "") + "亿";
  if (Math.abs(v) >= 1e4) return (v / 1e4).toFixed(2).replace(/\.?0+$/, "") + "万";
  return thousands(v);
}

/** 金额（元）：95818634 元 → 9581.86万元 */
function cnMoney(yuan) {
  const v = Number(yuan);
  if (!Number.isFinite(v)) return String(yuan);
  if (Math.abs(v) >= 1e8) return (v / 1e8).toFixed(2).replace(/\.?0+$/, "") + "亿元";
  if (Math.abs(v) >= 1e4) return (v / 1e4).toFixed(2).replace(/\.?0+$/, "") + "万元";
  return v.toFixed(2) + "元";
}

/** 相对时间：毫秒时间戳或日期串 → "3 天前" */
function ago(ms) {
  const t = typeof ms === "number" ? ms : Date.parse(ms);
  if (!Number.isFinite(t)) return null;
  const d = Date.now() - t;
  if (d < 0) return "刚刚";
  const min = Math.floor(d / 60000);
  if (min < 1) return "刚刚";
  if (min < 60) return `${min} 分钟前`;
  const h = Math.floor(min / 60);
  if (h < 24) return `${h} 小时前`;
  const day = Math.floor(h / 24);
  if (day < 30) return `${day} 天前`;
  const mo = Math.floor(day / 30);
  if (mo < 12) return `${mo} 个月前`;
  return `${Math.floor(mo / 12)} 年前`;
}

/** 日期：unix 秒 → 2020-01-01 */
const ymd = (sec) => new Date(sec * 1000).toISOString().slice(0, 10);

/** 风速 km/h → 蒲福风级 + 中文描述（国内习惯说"几级风"） */
function windLevel(kmh) {
  const v = Number(kmh);
  if (!Number.isFinite(v)) return null;
  const table = [
    [1, 0, "无风"], [5, 1, "软风"], [11, 2, "轻风"], [19, 3, "微风"], [28, 4, "和风"],
    [38, 5, "清风"], [49, 6, "强风"], [61, 7, "疾风"], [74, 8, "大风"], [88, 9, "烈风"],
    [102, 10, "狂风"], [117, 11, "暴风"], [999, 12, "飓风"],
  ];
  for (const [max, lv, label] of table) if (v <= max) return `${lv}级（${label}）`;
  return null;
}

/** 风向角度 → 中文方位 */
function windDir(deg) {
  if (!Number.isFinite(Number(deg))) return null;
  const dirs = ["北", "东北", "东", "东南", "南", "西南", "西", "西北"];
  return dirs[Math.round(Number(deg) / 45) % 8] + "风";
}

/** 按温度给穿衣建议 */
function dressTip(t) {
  const v = Number(t);
  if (!Number.isFinite(v)) return null;
  if (v >= 30) return "炎热，短袖短裤，注意防暑补水";
  if (v >= 25) return "热，短袖薄衫即可";
  if (v >= 20) return "舒适，长袖或薄外套";
  if (v >= 15) return "微凉，建议加件外套";
  if (v >= 10) return "凉，需要外套或薄毛衣";
  if (v >= 5) return "冷，厚外套加毛衣";
  if (v >= 0) return "寒冷，羽绒服或厚棉衣";
  return "严寒，注意防寒保暖";
}

/** 涨跌幅文字（国内习惯带 +/-） */
const chg = (pct) => {
  const v = Number(pct);
  if (!Number.isFinite(v)) return null;
  return `${v > 0 ? "+" : ""}${v.toFixed(2)}%`;
};
const signed = (n, d = 2) => {
  const v = Number(n);
  if (!Number.isFinite(v)) return null;
  return `${v > 0 ? "+" : ""}${v.toFixed(d)}`;
};

/** 带超时的 fetch JSON，失败抛错（由各工具统一兜底） */
async function getJson(url, ms = 8000, headers) {
  const r = await fetch(url, { signal: AbortSignal.timeout(ms), headers });
  if (!r.ok) throw new Error("HTTP " + r.status);
  return r.json();
}
/** 新浪行情：GBK 解码后取引号内字段数组 */
async function getSina(code) {
  const r = await fetch("https://hq.sinajs.cn/list=" + code, {
    signal: AbortSignal.timeout(8000),
    headers: { Referer: "https://finance.sina.com.cn" },
  });
  if (!r.ok) throw new Error("HTTP " + r.status);
  const txt = new TextDecoder("gbk").decode(await r.arrayBuffer());
  const m = txt.match(/"([^"]*)"/);
  return m ? m[1].split(",") : null;
}
const NET_ERR = "（网络或服务不可达），请稍后重试";
const OUT_SCHEMA = { schema: { type: "object", additionalProperties: false, properties: { output: { type: "json" } } }, render: (_a, v) => [{ type: "text", text: typeof v.output === "string" ? v.output : JSON.stringify(v.output, null, 2) }] };

// ── 服务：设置面板经 remote.liveData.* 读写配置 ────────────────────────
// 必须继承 TypertRemoteService：网关靠实例上的 typertRemote 绑定做发现。
class LiveDataService extends TypertRemoteService {
  constructor(ctx) {
    super(ctx, "liveData");
    this.config = loadConfig();
  }
  /** 读取当前配置 */
  async getConfig() {
    return { config: { ...this.config } };
  }
  /** 合并写入配置并返回新配置 */
  async updateConfig(patch) {
    if (patch !== null && typeof patch === "object" && !Array.isArray(patch)) {
      for (const k of Object.keys(DEFAULT_CONFIG)) {
        const v = patch[k];
        if (v === undefined || v === null) continue;
        if (typeof v !== typeof DEFAULT_CONFIG[k]) continue;
        if (k === "fxBaseAmount") {
          const n = Number(v);
          if (Number.isFinite(n) && n > 0) this.config[k] = n;
          continue;
        }
        const s = String(v).trim();
        if (s.length > 0) this.config[k] = s;
      }
      writeJson(CONFIG_FILE(), this.config);
    }
    return { config: { ...this.config } };
  }
}

// 供 cordis 校验插件配置用的 schema（插件自身配置存 JSON 文件）。
export const Config = null;

export async function apply(ctx, _config) {
  // 服务用于设置面板读写配置；若宿主环境不支持（如缺少 cordis 服务设施），
  // 降级为内置默认配置——10 个工具仍然可用，只是面板不可用。
  let service = null;
  try {
    service = new LiveDataService(ctx);
  } catch (e) {
    ctx.logger?.warn?.(`[dsh-live-data] settings service unavailable: ${String(e)}`);
  }
  // 工具读默认值时统一走这里，保证设置面板改完立即生效（服务实例同源）。
  const cfg = () => (service !== null ? service.config : DEFAULT_CONFIG);

  // ── 汇率 ──────────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "fx_live",
    description: "实时汇率查询与换算：从 open.er-api.com 取最新汇率，返回中文货币名、汇率、换算结果、百元报价、反向汇率与更新时间。默认货币对可在设置面板配置。",
    parameters: {
      from: { type: "string", description: "基准货币代码（如 USD/EUR/JPY/HKD），留空用设置里的默认值" },
      to: { type: "string", description: "目标货币代码（如 CNY），留空用设置里的默认值" },
      amount: { type: "number", description: "换算金额，留空用设置里的默认值" },
    },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const c = cfg();
      const from = String(a.from || c.defaultFxFrom).toUpperCase();
      const to = String(a.to || c.defaultFxTo).toUpperCase();
      const amount = Number(a.amount) > 0 ? Number(a.amount) : Number(c.fxBaseAmount) || 100;
      try {
        const j = await getJson("https://open.er-api.com/v6/latest/" + encodeURIComponent(from));
        const rates = j.rates || {};
        const rate = rates[to];
        if (!rate) return { output: { error: `暂不支持 ${from} → ${to}`, 可用货币示例: Object.keys(rates).slice(0, 24) } };
        return { output: {
          币种: `${cnCur(from)} → ${cnCur(to)}`,
          汇率: `1 ${from} = ${rate} ${to}`,
          换算: `${amount} ${from} = ${Math.round(amount * rate * 100) / 100} ${to}`,
          百元报价: `100 ${from} = ${Math.round(rate * 100 * 100) / 100} ${to}`,
          反向汇率: `1 ${to} = ${Math.round((1 / rate) * 10000) / 10000} ${from}`,
          更新时间: j.time_last_update_utc || null,
          说明: "数据来自 open.er-api.com（约每日更新）。仅供参考，实际成交以银行牌价为准。",
        } };
      } catch (e) {
        return { output: { error: "实时汇率获取失败" + NET_ERR } };
      }
    })(args),
  }));

  // ── 天气 ──────────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "weather_live",
    description: "实时天气：经 Open-Meteo 地理编码定位城市，返回天气现象、温度、体感、今日最高最低、湿度、风力（级）、风向、降水概率与穿衣建议。默认城市可在设置面板配置。",
    parameters: { city: { type: "string", description: "城市名（如 北京/上海/杭州），留空用设置里的默认值" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const city = String(a.city || cfg().defaultCity);
      try {
        const gj = await getJson("https://geocoding-api.open-meteo.com/v1/search?name=" + encodeURIComponent(city) + "&count=1&language=zh", 10000);
        const loc = gj.results && gj.results[0];
        if (!loc) return { output: { error: "未找到城市：" + city } };
        const wj = await getJson(
          `https://api.open-meteo.com/v1/forecast?latitude=${loc.latitude}&longitude=${loc.longitude}` +
          "&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,wind_direction_10m" +
          "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&timezone=auto&forecast_days=1",
          10000,
        );
        const c = wj.current || {};
        const d = wj.daily || {};
        const desc = { 0: "晴", 1: "基本晴", 2: "多云", 3: "阴", 45: "雾", 48: "冻雾", 51: "毛毛雨", 53: "小雨", 55: "中雨", 61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒", 80: "阵雨", 81: "强阵雨", 82: "暴雨", 85: "阵雪", 86: "强阵雪", 95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷暴" }[c.weather_code] || `天气代码${c.weather_code}`;
        const rainPct = d.precipitation_probability_max && d.precipitation_probability_max[0];
        return { output: {
          城市: loc.name + (loc.country_code ? `（${loc.country_code}）` : ""),
          天气: desc,
          温度: `${c.temperature_2m}℃`,
          体感温度: `${c.apparent_temperature}℃`,
          今日气温: (d.temperature_2m_max && d.temperature_2m_min) ? `${d.temperature_2m_min[0]}℃ ~ ${d.temperature_2m_max[0]}℃` : null,
          湿度: `${c.relative_humidity_2m}%`,
          风力: windLevel(c.wind_speed_10m),
          风向: windDir(c.wind_direction_10m),
          降水量: `${c.precipitation ?? 0} mm`,
          降水概率: rainPct != null ? `${rainPct}%` : null,
          穿衣建议: dressTip(c.apparent_temperature ?? c.temperature_2m),
          观测时间: c.time,
          说明: "数据来自 Open-Meteo（免费实时气象），预报请以当地气象台为准。",
        } };
      } catch (e) {
        return { output: { error: "实时天气获取失败" + NET_ERR } };
      }
    })(args),
  }));

  // ── npm 包 ────────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "npm_live",
    description: "npm 包最新版本：从 npm registry 返回最新版本号、发布时间（距今）、简介与安装命令。",
    parameters: { package: { type: "string", description: "npm 包名（如 express/vue），默认express" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const pkg = String(a.package || "express");
      try {
        const j = await getJson("https://registry.npmjs.org/" + encodeURIComponent(pkg));
        const latest = j["dist-tags"] && j["dist-tags"].latest;
        const modified = j.time && j.time.modified;
        return { output: {
          包名: pkg,
          最新版本: latest,
          发布时间: modified ? `${String(modified).slice(0, 10)}（${ago(modified)}）` : null,
          简介: j.description || null,
          安装命令: latest ? `npm install ${pkg}@${latest}` : null,
          说明: "数据来自 npm registry（实时）。",
        } };
      } catch (e) {
        return { output: { error: `npm 包查询失败${NET_ERR}（也可能包不存在：${pkg}）` } };
      }
    })(args),
  }));

  // ── GitHub 仓库 ───────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "github_live",
    description: "GitHub 仓库信息：返回 star/fork/开放 issue 数（千分位）、主语言、最近更新（距今）、许可证与主页。默认仓库可在设置面板配置。",
    parameters: { repo: { type: "string", description: "GitHub 仓库（owner/repo，如 microsoft/vscode），留空用设置里的默认值" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const repo = String(a.repo || cfg().defaultRepo);
      try {
        const j = await getJson("https://api.github.com/repos/" + repo, 8000, { "User-Agent": "dsh-live-data" });
        return { output: {
          仓库: j.full_name || repo,
          Star数: thousands(j.stargazers_count),
          复刻数: thousands(j.forks_count),
          开放Issue: thousands(j.open_issues_count),
          主语言: j.language || null,
          简介: j.description || null,
          最近更新: j.updated_at ? `${String(j.updated_at).slice(0, 10)}（${ago(j.updated_at)}）` : null,
          许可证: (j.license && j.license.spdx_id) || null,
          主页: j.html_url || `https://github.com/${repo}`,
          说明: "数据来自 GitHub API（实时）。未认证有速率限制。",
        } };
      } catch (e) {
        return { output: { error: `GitHub 查询失败${NET_ERR}（也可能仓库不存在：${repo}）` } };
      }
    })(args),
  }));

  // ── PyPI 包 ───────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "pypi_live",
    description: "PyPI 包最新版本：从清华 PyPI 镜像 simple 索引解析并返回最新稳定版与安装命令。",
    parameters: { package: { type: "string", description: "PyPI 包名（如 requests/numpy），默认requests" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const pkg = String(a.package || "requests");
      try {
        const r = await fetch("https://pypi.tuna.tsinghua.edu.cn/simple/" + encodeURIComponent(pkg) + "/", {
          signal: AbortSignal.timeout(12000), headers: { "User-Agent": "dsh-live-data/0.1" },
        });
        if (r.status === 404) return { output: { error: "PyPI 包不存在：" + pkg } };
        if (!r.ok) throw new Error("HTTP " + r.status);
        const html = await r.text();
        const files = [...html.matchAll(/href="[^"]*"[^>]*>([^<]+)<\/a>/g)].map((m) => m[1]);
        if (!files.length) return { output: { error: "未解析到版本：" + pkg } };
        const vers = files.map((f) => {
          const base = f.replace(/\.(tar\.gz|whl|zip)$/, "");
          const m = base.match(/-([0-9][0-9a-zA-Z.]*)/);
          return m ? m[1] : null;
        }).filter((v) => v && !/(rc|dev|a\d|b\d|post)/i.test(v));
        const latest = vers.sort((x, y) => {
          const A = x.split(".").map((n) => parseInt(n) || 0), B = y.split(".").map((n) => parseInt(n) || 0);
          for (let i = 0; i < 4; i++) if ((A[i] || 0) !== (B[i] || 0)) return (A[i] || 0) - (B[i] || 0);
          return 0;
        }).pop() || vers[0];
        return { output: {
          包名: pkg,
          最新版本: latest,
          安装命令: latest ? `pip install ${pkg}==${latest}` : null,
          说明: "数据来自清华 PyPI 镜像 simple 索引（实时，国内访问快）。",
        } };
      } catch (e) {
        return { output: { error: "PyPI 查询失败" + NET_ERR } };
      }
    })(args),
  }));

  // ── B站视频 ───────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "bilibili_live",
    description: "B站视频信息：按 BV 号返回标题、UP主、播放/点赞/投币/收藏/分享/弹幕数（万/亿 单位）、发布日期与时长。",
    parameters: { bvid: { type: "string", description: "B站视频 BV 号（如 BV1GJ411x7h7），默认BV1GJ411x7h7" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const bvid = String(a.bvid || "BV1GJ411x7h7");
      try {
        const j = await getJson("https://api.bilibili.com/x/web-interface/view?bvid=" + encodeURIComponent(bvid), 10000,
          { "User-Agent": "Mozilla/5.0", Referer: "https://www.bilibili.com" });
        if (j.code !== 0 || !j.data) return { output: { error: `未找到视频：${bvid}（${j.message || "code " + j.code}）` } };
        const d = j.data, s = d.stat || {};
        const sec = Number(d.duration) || 0;
        return { output: {
          标题: d.title,
          UP主: d.owner && d.owner.name,
          播放量: cnCount(s.view),
          点赞: cnCount(s.like),
          投币: cnCount(s.coin),
          收藏: cnCount(s.favorite),
          分享: cnCount(s.share),
          弹幕: cnCount(s.danmaku),
          发布日期: d.pubdate ? ymd(d.pubdate) : null,
          时长: `${Math.floor(sec / 60)}分${String(sec % 60).padStart(2, "0")}秒`,
          链接: `https://www.bilibili.com/video/${bvid}`,
          说明: "数据来自 B站公开 API（实时）。",
        } };
      } catch (e) {
        return { output: { error: "B站视频查询失败" + NET_ERR } };
      }
    })(args),
  }));

  // ── A股行情 ───────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "stock_live",
    description: "A股实时行情：按代码（600519 或 sh600519）返回股票名称、现价、涨跌额与涨跌幅、今开/最高/最低/昨收、成交量、成交额与时间。默认股票可在设置面板配置。",
    parameters: { code: { type: "string", description: "A股代码（如 600519 贵州茅台 / 000001 平安银行），留空用设置里的默认值" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const raw = String(a.code || cfg().defaultStock).trim().toLowerCase();
      const bare = raw.replace(/^(sh|sz|bj)/, "");
      const prefix = /^(sh|sz|bj)/.test(raw)
        ? raw.slice(0, 2)
        : (bare.startsWith("6") || bare.startsWith("5") || bare.startsWith("9") ? "sh" : "sz");
      try {
        const f = await getSina(prefix + bare);
        if (!f || !f[0]) return { output: { error: `未找到股票 ${prefix}${bare}，请检查代码（如 600519 或 000001）` } };
        const name = f[0], open = Number(f[1]), prev = Number(f[2]), price = Number(f[3]);
        const high = Number(f[4]), low = Number(f[5]);
        const diff = price - prev;
        const pct = prev > 0 ? (diff / prev) * 100 : 0;
        const vol = Number(f[8]), amt = Number(f[9]);
        return { output: {
          股票: `${name}（${prefix}${bare}）`,
          现价: `${price.toFixed(2)} 元`,
          涨跌: `${signed(diff)} 元（${chg(pct)}）`,
          今开: `${open.toFixed(2)} 元`,
          昨收: `${prev.toFixed(2)} 元`,
          最高: `${high.toFixed(2)} 元`,
          最低: `${low.toFixed(2)} 元`,
          成交量: Number.isFinite(vol) ? cnCount(vol) + "股" : null,
          成交额: Number.isFinite(amt) ? cnMoney(amt) : null,
          日期: f[30] || null,
          时间: f[31] || null,
          说明: "数据来自新浪财经（实时行情），仅供个人参考，不构成投资建议。",
        } };
      } catch (e) {
        return { output: { error: "实时行情获取失败" + NET_ERR } };
      }
    })(args),
  }));

  // ── 大盘指数 ──────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "index_live",
    description: "大盘指数实时行情：返回上证/深证/创业板/沪深300/科创50 的现价（点）、涨跌额、涨跌幅与成交额（亿元）。默认指数可在设置面板配置。",
    parameters: { index: { type: "string", description: "指数：上证/深证/创业板/沪深300/科创50，或 all 全部；留空用设置里的默认值" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const MAP = {
        上证: ["sh000001", "上证指数"], 深证: ["sz399001", "深证成指"],
        创业板: ["sz399006", "创业板指"], 沪深300: ["sh000300", "沪深300"],
        科创50: ["sh000688", "科创50"],
      };
      const key = String(a.index || cfg().defaultIndex);
      let want;
      if (key.toLowerCase() === "all") want = Object.entries(MAP);
      else {
        const k = Object.keys(MAP).find((x) => x === key || MAP[x][1] === key);
        if (!k) return { output: { error: `未知指数：${key}`, 可选: Object.keys(MAP).concat("all") } };
        want = [[k, MAP[k]]];
      }
      try {
        const r = await fetch("https://hq.sinajs.cn/list=" + want.map(([, v]) => v[0]).join(","), {
          signal: AbortSignal.timeout(8000), headers: { Referer: "https://finance.sina.com.cn" },
        });
        const txt = new TextDecoder("gbk").decode(await r.arrayBuffer());
        const lines = [...txt.matchAll(/hq_str_\w+="([^"]*)"/g)].map((m) => m[1]);
        const out = {};
        want.forEach(([, [code, cn]], i) => {
          const f = (lines[i] || "").split(",");
          if (!f[0]) return;
          const price = Number(f[3]), prev = Number(f[2]);
          const diff = price - prev;
          const pct = prev > 0 ? (diff / prev) * 100 : 0;
          const amt = Number(f[9]);
          out[cn] = {
            现价: `${price.toFixed(2)} 点`,
            涨跌: `${signed(diff)} 点（${chg(pct)}）`,
            今开: Number(f[1]) ? `${Number(f[1]).toFixed(2)} 点` : null,
            最高: Number(f[4]) ? `${Number(f[4]).toFixed(2)} 点` : null,
            最低: Number(f[5]) ? `${Number(f[5]).toFixed(2)} 点` : null,
            成交额: Number.isFinite(amt) ? cnMoney(amt) : null,
            日期: f[30] || null,
            时间: f[31] || null,
          };
        });
        if (!Object.keys(out).length) return { output: { error: "未取到指数数据，请稍后重试" } };
        return { output: { 指数: out, 说明: "数据来自新浪财经（实时，约每3秒更新）。仅供参考，不构成投资建议。" } };
      } catch (e) {
        return { output: { error: "指数行情获取失败" + NET_ERR } };
      }
    })(args),
  }));

  // ── 金价（上金所元/克 + 国际美元/盎司）───────────────────────────
  ctx.tools.register(defineTool({
    name: "gold_live",
    description: "金价查询：返回上金所 Au99.99 国内金价（元/克）、国际伦敦金价（美元/盎司）、按实时汇率折算的元/克参考价与两者价差。重点单位可在设置面板配置。",
    parameters: { unit: { type: "string", description: "重点展示单位：克（国内习惯）/ 盎司；留空用设置里的默认值" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const OZ = 31.1035; // 1 金衡盎司 = 31.1035 克
      const unit = String(a.unit || cfg().goldUnit);
      try {
        // 上金所 Au99.99（沪金99）：f[0]=最新 f[2]=今开 f[4]=最高 f[5]=最低 f[7]=昨收 f[6]=时间 f[12]=日期
        const sge = await getSina("gds_AU9999");
        // 国际伦敦金：f[0]=最新(美元/盎司) f[4]=最高 f[5]=最低 f[7]=昨收 f[6]=时间 f[12]=日期
        const intl = await getSina("hf_XAU");
        let usdCny = null;
        try {
          const fx = await getJson("https://open.er-api.com/v6/latest/USD");
          usdCny = fx.rates && fx.rates.CNY;
        } catch { /* 汇率取不到时仍返回国际价 */ }

        const out = {};
        if (sge && sge[0]) {
          const p = Number(sge[0]), prev = Number(sge[7]);
          const diff = p - prev;
          const pct = prev > 0 ? (diff / prev) * 100 : 0;
          out["上金所 Au99.99（国内原料金价）"] = {
            最新价: `${p.toFixed(2)} 元/克`,
            涨跌: prev ? `${signed(diff)} 元/克（${chg(pct)}）` : null,
            今开: Number(sge[2]) ? `${Number(sge[2]).toFixed(2)} 元/克` : null,
            最高: Number(sge[4]) ? `${Number(sge[4]).toFixed(2)} 元/克` : null,
            最低: Number(sge[5]) ? `${Number(sge[5]).toFixed(2)} 元/克` : null,
            时间: `${sge[12] || ""} ${sge[6] || ""}`.trim() || null,
          };
        }
        if (intl && intl[0]) {
          const p = Number(intl[0]), prev = Number(intl[7]);
          const diff = p - prev;
          const pct = prev > 0 ? (diff / prev) * 100 : 0;
          const entry = {
            最新价: `${p.toFixed(2)} 美元/盎司`,
            涨跌: prev ? `${signed(diff)} 美元（${chg(pct)}）` : null,
            最高: Number(intl[4]) ? `${Number(intl[4]).toFixed(2)} 美元/盎司` : null,
            最低: Number(intl[5]) ? `${Number(intl[5]).toFixed(2)} 美元/盎司` : null,
            时间: `${intl[12] || ""} ${intl[6] || ""}`.trim() || null,
          };
          if (usdCny) {
            const perGram = (p * usdCny) / OZ;
            entry["按汇率折算"] = `${perGram.toFixed(2)} 元/克（1 美元 = ${usdCny} 元）`;
            if (sge && sge[0]) entry["与上金所价差"] = `${signed(Number(sge[0]) - perGram)} 元/克（国内溢价）`;
          }
          out["国际伦敦金（现货黄金）"] = entry;
        }
        if (!Object.keys(out).length) return { output: { error: "金价获取失败，请稍后重试" } };
        return { output: {
          重点单位: unit === "盎司" ? "美元/盎司" : "元/克",
          金价: out,
          换算公式: "国内价（元/克）= 国际价（美元/盎司）× 美元兑人民币汇率 ÷ 31.1035",
          说明: "数据来自新浪财经（上金所 Au99.99 与国际伦敦金，实时）。金店零售价含加工费与品牌溢价，会高于此原料价。",
        } };
      } catch (e) {
        return { output: { error: "金价获取失败" + NET_ERR } };
      }
    })(args),
  }));

  // ── IP 归属地 ─────────────────────────────────────────────────────
  ctx.tools.register(defineTool({
    name: "ip_live",
    description: "IP 归属地查询：经 HTTPS 从 api.ip.sb 查询指定 IP 的国家地区（中文）、省份、城市、运营商、ASN 与经纬度。默认 IP 可在设置面板配置。",
    parameters: { ip: { type: "string", description: "要查询的 IP（如 8.8.8.8 / 1.1.1.1），留空用设置里的默认值" } },
    output: OUT_SCHEMA,
    execute: async (args) => (async (a) => {
      const ip = String(a.ip || cfg().defaultIp).trim();
      try {
        const j = await getJson("https://api.ip.sb/geoip/" + encodeURIComponent(ip), 8000, { "User-Agent": "dsh-live-data/0.1" });
        const CN = { CN: "中国", US: "美国", JP: "日本", KR: "韩国", SG: "新加坡", HK: "中国香港", TW: "中国台湾", GB: "英国", DE: "德国", FR: "法国", RU: "俄罗斯", CA: "加拿大", AU: "澳大利亚", IN: "印度", NL: "荷兰", BR: "巴西" };
        return { output: {
          IP: j.ip || ip,
          国家地区: CN[j.country_code] ? `${CN[j.country_code]}（${j.country_code}）` : j.country,
          省份州: j.region || null,
          城市: j.city || null,
          运营商: j.isp || null,
          ASN: j.asn ? `AS${j.asn}${j.organization ? `（${j.organization}）` : ""}` : null,
          经纬度: (j.latitude != null && j.longitude != null) ? `${j.latitude}, ${j.longitude}` : null,
          说明: "数据来自 api.ip.sb（HTTPS，实时 IP 归属地）。",
        } };
      } catch (e) {
        return { output: { error: `IP 查询失败${NET_ERR}（也可能不是有效 IP：${ip}）` } };
      }
    })(args),
  }));
}
