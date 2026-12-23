/**
 * HA-FARM OS — Self-Contained Vector Charts
 * 1. Semi-Circular Multicolor Segmented Health Gauge (Cove Spatial style)
 * 2. Dual-Zone Glowing Spline Area Chart (Dark Glass Spatial style)
 * 3. Dual-Zone Stacked Hatched-Purple / Black Bar Chart (Light Bento Spectra style)
 */

window.HaFarmCharts = (function () {
  function polarToCartesian(cx, cy, r, angleDeg) {
    const rad = ((angleDeg - 180) * Math.PI) / 180;
    return {
      x: cx + r * Math.cos(rad),
      y: cy + r * Math.sin(rad),
    };
  }

  function arcPath(cx, cy, r, startDeg, endDeg) {
    const start = polarToCartesian(cx, cy, r, startDeg);
    const end = polarToCartesian(cx, cy, r, endDeg);
    const largeArc = endDeg - startDeg > 180 ? 1 : 0;
    return `M ${start.x.toFixed(2)} ${start.y.toFixed(2)} A ${r} ${r} 0 ${largeArc} 1 ${end.x.toFixed(2)} ${end.y.toFixed(2)}`;
  }

  function renderHealthGauge(container, score, isDark) {
    if (!container) return;
    const clamped = Math.max(0, Math.min(100, Number(score) || 0));
    const cx = 140;
    const cy = 128;
    const r = 92;
    const trackColor = isDark ? 'rgba(255,255,255,0.09)' : 'rgba(20,20,22,0.08)';
    const textMain = isDark ? '#F5F6F9' : '#141416';
    const textSub = isDark ? '#9CA3AF' : '#6B7280';

    // Multicolor segments up to clamped%
    const totalAngle = (clamped / 100) * 180;
    const colors = ['#3B82F6', '#EC4899', '#06B6D4', '#A855F7', '#22C55E'];
    const segCount = colors.length;
    const segSpan = totalAngle / segCount;
    const gap = 3.5;

    let segsSvg = '';
    for (let i = 0; i < segCount; i++) {
      const a0 = i * segSpan + (i === 0 ? 0 : gap / 2);
      const a1 = (i + 1) * segSpan - (i === segCount - 1 ? 0 : gap / 2);
      if (a1 - a0 > 1) {
        segsSvg += `<path d="${arcPath(cx, cy, r, a0, a1)}" fill="none" stroke="${colors[i]}" stroke-width="15" stroke-linecap="butt" />`;
      }
    }

    container.innerHTML = `
      <svg viewBox="0 0 280 154" xmlns="http://www.w3.org/2000/svg">
        <path d="${arcPath(cx, cy, r, 0, 180)}" fill="none" stroke="${trackColor}" stroke-width="15" stroke-linecap="round" />
        ${segsSvg}
        <text x="${cx}" y="${cy - 22}" text-anchor="middle" fill="${textMain}" font-size="32" font-weight="800" style="font-variant-numeric:tabular-nums">${clamped.toFixed(1)}%</text>
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" fill="${textSub}" font-size="11.5" font-weight="500">3-Chip Redundancy Score</text>
        <text x="${cx}" y="${cy + 16}" text-anchor="middle" fill="${textSub}" font-size="10.5">Target 95%+ • Edge Safe</text>
      </svg>
    `;
  }

  function buildSmoothPath(points) {
    if (points.length < 2) return '';
    let d = `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`;
    for (let i = 0; i < points.length - 1; i++) {
      const p0 = points[Math.max(0, i - 1)];
      const p1 = points[i];
      const p2 = points[i + 1];
      const p3 = points[Math.min(points.length - 1, i + 2)];
      const cp1x = p1.x + (p2.x - p0.x) / 6;
      const cp1y = p1.y + (p2.y - p0.y) / 6;
      const cp2x = p2.x - (p3.x - p1.x) / 6;
      const cp2y = p2.y - (p3.y - p1.y) / 6;
      d += ` C ${cp1x.toFixed(1)} ${cp1y.toFixed(1)}, ${cp2x.toFixed(1)} ${cp2y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
    }
    return d;
  }

  function renderDualZoneChart(container, history, theme) {
    if (!container || !history || history.length === 0) return;

    const w = 520;
    const h = 200;
    const padL = 36;
    const padR = 14;
    const padT = 22;
    const padB = 26;
    const plotW = w - padL - padR;
    const plotH = h - padT - padB;

    if (theme === 'light') {
      // Spectra-style stacked bar chart: Black bottom (ESP32 Ref Temp) + Diagonal-hatched Purple top (Mega Soil/Temp)
      const bars = history.slice(-10);
      const stepX = plotW / Math.max(1, bars.length);
      const barW = Math.min(26, stepX * 0.56);

      let barsSvg = '';
      bars.forEach((pt, idx) => {
        const cx = padL + idx * stepX + stepX / 2;
        const x = cx - barW / 2;
        const espTemp = Number(pt.esp_t || 28);
        const soilVal = Number(pt.soil_bal || 40);
        const h1 = Math.max(18, ((espTemp - 18) / 20) * (plotH * 0.45));
        const h2 = Math.max(18, (soilVal / 85) * (plotH * 0.52));
        const y1 = padT + plotH - h1;
        const y2 = y1 - h2 - 3;
        const dt = new Date(pt.time * 1000);
        const lbl = `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;

        barsSvg += `
          <rect x="${x.toFixed(1)}" y="${y1.toFixed(1)}" width="${barW.toFixed(1)}" height="${h1.toFixed(1)}" rx="6" fill="#18181B" />
          <rect x="${x.toFixed(1)}" y="${Math.max(padT, y2).toFixed(1)}" width="${barW.toFixed(1)}" height="${h2.toFixed(1)}" rx="6" fill="url(#purpleHatch)" />
          <text x="${cx.toFixed(1)}" y="${h - 6}" text-anchor="middle" fill="#8C93A3" font-size="9.5">${lbl}</text>
        `;
      });

      container.innerHTML = `
        <svg viewBox="0 0 ${w} ${h}" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <pattern id="purpleHatch" width="6" height="6" patternTransform="rotate(45 0 0)" patternUnits="userSpaceOnUse">
              <rect width="6" height="6" fill="#7C6DF2" />
              <line x1="0" y1="0" x2="0" y2="6" stroke="rgba(255,255,255,0.38)" stroke-width="2" />
            </pattern>
          </defs>
          <g stroke="rgba(20,20,22,0.06)" stroke-dasharray="3 3">
            <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" />
            <line x1="${padL}" y1="${padT + plotH * 0.5}" x2="${w - padR}" y2="${padT + plotH * 0.5}" />
            <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" />
          </g>
          <text x="6" y="${padT + 4}" fill="#8C93A3" font-size="9.5">80%</text>
          <text x="6" y="${padT + plotH * 0.5 + 4}" fill="#8C93A3" font-size="9.5">40%</text>
          <text x="12" y="${padT + plotH + 3}" fill="#8C93A3" font-size="9.5">0</text>
          ${barsSvg}
        </svg>
      `;
      return;
    }

    // Dark Glass Spatial Style: Smooth Glowing Blue-Violet Spline Area Chart (Cove Won Revenue style)
    const pts = history.slice(-24);
    const valsMega = pts.map((p) => Number(p.dht1_t || 28));
    const valsEsp = pts.map((p) => Number(p.esp_t || 27.8));
    const allV = valsMega.concat(valsEsp);
    const minV = Math.floor(Math.min(...allV) - 1);
    const maxV = Math.ceil(Math.max(...allV) + 1);
    const span = Math.max(1, maxV - minV);

    const mapPt = (val, i) => ({
      x: padL + (i / Math.max(1, pts.length - 1)) * plotW,
      y: padT + plotH - ((val - minV) / span) * plotH,
    });

    const megaCoords = valsMega.map(mapPt);
    const espCoords = valsEsp.map(mapPt);
    const megaPath = buildSmoothPath(megaCoords);
    const espPath = buildSmoothPath(espCoords);
    const areaPath = `${megaPath} L ${megaCoords[megaCoords.length - 1].x.toFixed(1)} ${(padT + plotH).toFixed(1)} L ${megaCoords[0].x.toFixed(1)} ${(padT + plotH).toFixed(1)} Z`;

    // Find peak point for Cove-style floating callout
    let peakIdx = 0;
    valsMega.forEach((v, idx) => {
      if (v > valsMega[peakIdx]) peakIdx = idx;
    });
    const peak = megaCoords[peakIdx];

    let xLabels = '';
    const labelStep = Math.max(1, Math.floor(pts.length / 6));
    pts.forEach((pt, idx) => {
      if (idx % labelStep === 0 || idx === pts.length - 1) {
        const dt = new Date(pt.time * 1000);
        const lbl = `${String(dt.getHours()).padStart(2, '0')}:${String(dt.getMinutes()).padStart(2, '0')}`;
        xLabels += `<text x="${megaCoords[idx].x.toFixed(1)}" y="${h - 6}" text-anchor="middle" fill="#707585" font-size="9.5">${lbl}</text>`;
      }
    });

    container.innerHTML = `
      <svg viewBox="0 0 ${w} ${h}" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="splineFill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="#5B7CFA" stop-opacity="0.38" />
            <stop offset="100%" stop-color="#5B7CFA" stop-opacity="0.0" />
          </linearGradient>
          <filter id="glowLine" x="-20%" y="-20%" width="140%" height="140%">
            <feGaussianBlur stdDeviation="2.5" result="blur" />
            <feMerge>
              <feMergeNode in="blur" />
              <feMergeNode in="SourceGraphic" />
            </feMerge>
          </filter>
        </defs>
        <g stroke="rgba(255,255,255,0.06)">
          <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" />
          <line x1="${padL}" y1="${padT + plotH * 0.5}" x2="${w - padR}" y2="${padT + plotH * 0.5}" />
          <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" />
        </g>
        <text x="4" y="${padT + 4}" fill="#707585" font-size="9.5">${maxV}°C</text>
        <text x="4" y="${padT + plotH * 0.5 + 4}" fill="#707585" font-size="9.5">${((minV + maxV) / 2).toFixed(0)}°C</text>
        <text x="4" y="${padT + plotH + 3}" fill="#707585" font-size="9.5">${minV}°C</text>

        <path d="${areaPath}" fill="url(#splineFill)" />
        <path d="${espPath}" fill="none" stroke="rgba(168, 85, 247, 0.72)" stroke-width="1.8" stroke-dasharray="4 3" />
        <path d="${megaPath}" fill="none" stroke="#60A5FA" stroke-width="2.6" filter="url(#glowLine)" />

        <circle cx="${peak.x.toFixed(1)}" cy="${peak.y.toFixed(1)}" r="4.5" fill="#FFFFFF" stroke="#3B82F6" stroke-width="2.5" />
        <text x="${peak.x.toFixed(1)}" y="${Math.max(13, peak.y - 10).toFixed(1)}" text-anchor="middle" fill="#F5F6F9" font-size="10.5" font-weight="700">${valsMega[peakIdx].toFixed(1)}°C</text>
        ${xLabels}
      </svg>
    `;
  }

  return { renderHealthGauge, renderDualZoneChart };
})();
