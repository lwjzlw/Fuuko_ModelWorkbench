# HTML 与时间轴契约

适用于工作台固定的 HyperFrames 0.9.102。本说明覆盖新建简单项目最容易出错的地方；复杂嵌套、Canvas、3D 或媒体效果以当前引擎文档和 `hyperframes_check` 回执为准，不把不同渲染库的 `seek()` 接口混用。

## 项目与素材

项目有入口 `index.html`；图片、媒体、脚本与有使用权的字体放 `assets/`，用 `assets/...` 相对路径，不用 `/assets/...`。字体用本地文件的 `@font-face` 明确声明，检查中文和数字是否实际可用。首次截图前等待素材就绪；未加载资源造成的缺字或空白必须处理，不能作为风格留白交付。

GSAP 可以复用已安装 `hyperframes` 包中 `dist/vendor/npm/gsap@3.15.0/dist/gsap.min.js`，复制到当前项目的 `assets/gsap.min.js` 并保留版权头和其中的 [标准许可链接](https://gsap.com/standard-license)。当前包未附独立 GSAP 许可文件；需要分发素材时核对对应条款，不虚构已保留的文件。它有自己的 GSAP 许可，不能称为 HyperFrames 的 Apache-2.0。版本路径随运行时固定；找不到就检查安装包，不随意换成 CDN 或其他版本。

## 可被渲染器控制的状态

- 根合成声明 `data-composition-id`、`data-start="0"`、`data-duration`（秒）、`data-width` 与 `data-height`（像素）。根时长决定成片边界；内容超出的部分会被裁掉。
- 每个定时元素有稳定 `id`、`class="clip"`、`data-start` 和 `data-duration`。可见区间是左闭右开：最后状态应在结束前落定，不能只放在恰好结束的时刻。
- 每个合成建立一个暂停的 GSAP 时间轴，构造动画后注册到 `window.__timelines[compositionId]`。用明确起止值的 `fromTo` 或等价的无状态计算；跳到某秒不应依赖此前是否播放过。
- `data-track-index` 是编辑轨道，绘制层级由 `z-index` 决定。不要把不应重叠的片段仅靠调整轨道分开。
- 不对 `.clip` 本身动画控制 `display`、`visibility`、`autoAlpha`；对其中的内容元素做运动和透明度变化。被 GSAP 控制变换的元素，不再用 CSS `transform` 设置另一套变换。
- 不用 `Date.now()`、未固定种子的随机数、计时器或无限循环驱动画面。固定时间重复定位，应得到同样状态；普通实时网页动画不能直接当作时间轴。

下面只展示接口关系，正式作品的布局、内容与节奏需按用户主题设计：

```html
<script src="assets/gsap.min.js"></script>
<main id="film" data-composition-id="film" data-start="0"
      data-duration="6" data-width="1280" data-height="720">
  <section id="opening" class="clip" data-start="0" data-duration="6"
           data-track-index="0">
    <div id="opening-content">一条信息，清楚呈现</div>
  </section>
</main>
<script>
  const timeline = gsap.timeline({ paused: true });
  timeline.fromTo("#opening-content",
    { x: 60, opacity: 0 },
    { x: 0, opacity: 1, duration: 0.8, ease: "power3.out", immediateRender: false },
    0.2);
  window.__timelines = window.__timelines || {};
  window.__timelines.film = timeline;
</script>
```

多场景可拆到 `compositions/`。子场景的样式、标记和脚本放在 `<template>` 中，并按其 root 作用域书写样式；合成宿主、场景 id 和注册的时间轴键要对应。不要仅因增加层级就把页面拆成大量文件。

## 音视频与交付检查

媒体定位由 HyperFrames 管理，不在页面脚本里自行 `play()`、`pause()` 或 seek。需要保留视频原声时声明 `data-has-audio="true"`；否则明确静音。音乐、旁白或替代音效用单独 `<audio>`，每个音频元素必须有 `id`；不要给媒体加 `crossorigin`。时间属性放在视频元素本身，不只放外层包装。

声音应按任务需要决定，不因视频超过某个长度就自动加音乐。音轨存在只证明封装了音频，不证明音量、内容、切点或节奏已经合适。数据、字幕、口述和视觉叙事必须一致；自动合成或识别结果需要检查关键内容。

先用 `hyperframes_check` 和目标时刻静帧定位结构/排版问题，再验实际 MP4。开头、结尾、快速转场、文字替换或循环接缝都可能在稀疏截图之间出错；针对有疑问的段落补取相邻帧，不把几张静帧等同于检查过完整连续运动。
