/* charts.js — ECharts 初始化与实时更新
 * 暴露 window.MCCharts 供 dashboard.js 调用 */
(function () {
  var style = getComputedStyle(document.documentElement);
  var accent = style.getPropertyValue('--accent').trim();
  var accent2 = style.getPropertyValue('--accent2').trim();
  var ink = style.getPropertyValue('--ink').trim();
  var muted = style.getPropertyValue('--muted').trim();
  var rule = style.getPropertyValue('--rule').trim();
  var bg2 = style.getPropertyValue('--bg2').trim();
  var warn = style.getPropertyValue('--warn').trim();

  /* ---------- 图1：Token 吞吐（双序列面积图） ---------- */
  var MAX_POINTS = 40; // 约 80 秒窗口
  var labels = [];
  var inSeries = [];
  var outSeries = [];
  var now = Date.now();
  for (var i = MAX_POINTS - 1; i >= 0; i--) {
    labels.push(new Date(now - i * 2000).toTimeString().slice(0, 8));
    inSeries.push(0);
    outSeries.push(0);
  }

  var throughput = echarts.init(document.getElementById('chart-throughput'), null, { renderer: 'svg' });
  throughput.setOption({
    animation: false,
    tooltip: { trigger: 'axis', appendToBody: true },
    grid: { left: 44, right: 14, top: 18, bottom: 24 },
    legend: {
      data: ['输入 token/s', '输出 token/s'],
      textStyle: { color: muted, fontSize: 11 },
      top: 0, right: 8, itemWidth: 14, itemHeight: 8
    },
    xAxis: {
      type: 'category', data: labels, boundaryGap: false,
      axisLine: { lineStyle: { color: rule } },
      axisLabel: { color: muted, fontSize: 10, interval: 9 }
    },
    yAxis: {
      type: 'value',
      splitLine: { lineStyle: { color: rule } },
      axisLabel: { color: muted, fontSize: 10 }
    },
    series: [
      {
        name: '输入 token/s', type: 'line', data: inSeries,
        smooth: true, symbol: 'none',
        lineStyle: { color: accent, width: 2 },
        areaStyle: { color: accent, opacity: 0.12 }
      },
      {
        name: '输出 token/s', type: 'line', data: outSeries,
        smooth: true, symbol: 'none',
        lineStyle: { color: accent2, width: 2 },
        areaStyle: { color: accent2, opacity: 0.12 }
      }
    ]
  });
  window.addEventListener('resize', function () { throughput.resize(); });

  /* ---------- 图2：任务状态分布（环形图） ---------- */
  var dist = echarts.init(document.getElementById('chart-dist'), null, { renderer: 'svg' });
  dist.setOption({
    animation: false,
    tooltip: { trigger: 'item', appendToBody: true },
    legend: {
      bottom: 4, textStyle: { color: muted, fontSize: 11 },
      itemWidth: 12, itemHeight: 8
    },
    series: [{
      type: 'pie', radius: ['52%', '74%'], center: ['50%', '46%'],
      label: { color: ink, fontSize: 11, formatter: '{c}' },
      labelLine: { lineStyle: { color: muted } },
      itemStyle: { borderColor: bg2, borderWidth: 3 },
      data: [
        { name: '排队中', value: 0, itemStyle: { color: muted } },
        { name: '进行中', value: 0, itemStyle: { color: accent } },
        { name: '待审批', value: 0, itemStyle: { color: warn } },
        { name: '已完成', value: 0, itemStyle: { color: accent2 } }
      ]
    }]
  });
  window.addEventListener('resize', function () { dist.resize(); });

  /* ---------- 对外接口 ---------- */
  window.MCCharts = {
    pushThroughput: function (inTok, outTok) {
      labels.push(new Date().toTimeString().slice(0, 8));
      inSeries.push(inTok);
      outSeries.push(outTok);
      if (labels.length > MAX_POINTS) { labels.shift(); inSeries.shift(); outSeries.shift(); }
      throughput.setOption({ xAxis: { data: labels }, series: [{ data: inSeries }, { data: outSeries }] });
    },
    setDist: function (counts) {
      dist.setOption({ series: [{ data: [
        { name: '排队中', value: counts.queued, itemStyle: { color: muted } },
        { name: '进行中', value: counts.running, itemStyle: { color: accent } },
        { name: '待审批', value: counts.review, itemStyle: { color: warn } },
        { name: '已完成', value: counts.done, itemStyle: { color: accent2 } }
      ] }] });
    }
  };
})();
