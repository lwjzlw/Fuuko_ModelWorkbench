/**
 * dsh-live-data 的 Host 面 Typert 清单（由 typert-loader 自动扫描注册）。
 * 声明设置面板要用的两个 RPC：读取配置、合并写入配置。
 */

import { z } from "zod";

const num = z.number();

// 配置（设置面板可写）
const configSchema = z.object({
  defaultCity: z.string(),
  defaultStock: z.string(),
  defaultFxFrom: z.string(),
  defaultFxTo: z.string(),
  fxBaseAmount: num,
  defaultIndex: z.string(),
  goldUnit: z.string(),
  defaultIp: z.string(),
  defaultRepo: z.string(),
});

const resultSchema = z.object({ config: configSchema });

// updateConfig 的 patch：允许部分字段
const patchSchema = z.object({
  defaultCity: z.string().optional(),
  defaultStock: z.string().optional(),
  defaultFxFrom: z.string().optional(),
  defaultFxTo: z.string().optional(),
  fxBaseAmount: num.optional(),
  defaultIndex: z.string().optional(),
  goldUnit: z.string().optional(),
  defaultIp: z.string().optional(),
  defaultRepo: z.string().optional(),
});

const _result$codec = { mode: "strict", typeSymbol: "dsh-live-data#ConfigResult", schema: resultSchema };
const _patch$codec = { mode: "strict", typeSymbol: "dsh-live-data#ConfigPatch", schema: patchSchema };

export const TYPERT = {
  package: "dsh-live-data",
  face: "host",
  schemas: [],
  invocations: [
    {
      id: "dsh-live-data#liveData/getConfig",
      service: "liveData",
      namespace: "liveData",
      method: "getConfig",
      invocation: { kind: "direct" },
      parameters: [],
      result: _result$codec,
    },
    {
      id: "dsh-live-data#liveData/updateConfig",
      service: "liveData",
      namespace: "liveData",
      method: "updateConfig",
      invocation: { kind: "direct" },
      parameters: [{ name: "patch", wire: "patch", source: "json", codec: _patch$codec }],
      result: _result$codec,
    },
  ],
  model: {
    services: [
      {
        key: "liveData",
        exportName: "liveData",
        description: "实时数据插件的设置服务：读写各工具的默认参数（默认城市/股票/货币对/指数、金价单位、汇率基数）。Settings service for the live-data plugin.",
        summary: "实时数据设置服务 (dsh-live-data settings service)。",
        tags: [],
        jsDoc: "/** 实时数据设置服务(ctx.liveData)。dsh-live-data settings service (ctx.liveData). */",
        members: [
          {
            kind: "method",
            name: "getConfig",
            signature: "getConfig(): { config: LiveDataConfig }",
            documentation: {
              description: "返回当前默认参数配置。Return the current default-argument configuration.",
              summary: "读取当前配置。Read the current configuration.",
              tags: [],
              jsDoc: "/**\n * 读取当前默认参数配置。\n * @returns 配置快照。\n * Read the current default-argument configuration.\n * @returns The configuration snapshot.\n */",
            },
          },
          {
            kind: "method",
            name: "updateConfig",
            signature: "updateConfig(patch: ConfigPatch): { config: LiveDataConfig }",
            documentation: {
              description: "合并写入默认参数配置并返回新配置。Merge a configuration patch and return the new configuration.",
              summary: "更新配置并返回新配置。Update the configuration and return the new one.",
              tags: [],
              jsDoc: "/**\n * 合并写入默认参数配置。\n * @param patch - 配置补丁。\n * @returns 更新后的配置。\n * Merge a configuration patch.\n * @param patch - The configuration patch.\n * @returns The updated configuration.\n */",
            },
          },
        ],
        types: [],
      },
    ],
    events: [],
    objects: [],
  },
};

export default TYPERT;
