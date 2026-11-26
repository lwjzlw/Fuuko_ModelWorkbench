# Changelog

## 0.1.1

- 宿主运行时包(`@deepseek-ai/dsh-tools`、`@deepseek-ai/dsh-client-*`、`@deepseek-ai/cordis`、`react`)改为**可选** peer。它们是 DSH 宿主自带的,此前声明成必需 peer 会让 npm 从公共 registry 自动安装,而 `@deepseek-ai/dsh-tools` 的公开版本又依赖未发布的 `@deepseek-ai/dsh-paths`,导致 `npm install dsh-live-data` 直接 E404 失败。
- 补充 `repository` / `homepage` / `bugs` 元数据;README 增加 npm 安装方式与徽章。

## 0.1.0

- 首次发布:10 个实时数据工具(fx_live / weather_live / npm_live / github_live / pypi_live / bilibili_live / stock_live / index_live / gold_live / ip_live),覆盖 8 个免密钥公开接口。
- 设置面板可配置各工具的默认参数(默认城市/股票/货币对/指数/金价单位/IP/仓库)。
