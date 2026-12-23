/**
 * HA-FARM OS — Frontend Application Controller
 * - Dual Theme Switcher (Dark Glass Spatial <-> Light Bento)
 * - JWT Auth + RBAC enforcement
 * - Real-time WebSocket client (/ws/realtime)
 * - 2-Phase Confirmation Modal + Pending ACK states
 * - Remote EEPROM Calibration & CSV Audit Export
 */

(function () {
  const state = {
    theme: localStorage.getItem('hafarm_theme') || 'dark',
    tab: 'overview',
    token: sessionStorage.getItem('hafarm_token') || '',
    user: JSON.parse(sessionStorage.getItem('hafarm_user') || 'null'),
    ws: null,
    telemetry: null,
    mode: 'sim',
    mqttBroker: null,
    mqttConnected: true,
    lanIps: [],
    espPeer: null,
    history: [],
    historyRange: '24h',
    audit: [],
    fsmEvents: [],
    calTarget: 1,
    pendingModalAction: null,
  };

  const $ = (sel) => document.querySelector(sel);
  const $$ = (sel) => Array.from(document.querySelectorAll(sel));

  // ── Toast Notifications ──────────────────────────────────────────────────
  function toast(msg, kind = 'info') {
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.textContent = msg;
    $('#toast-container').appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  // ── Theme Management ─────────────────────────────────────────────────────
  function setTheme(theme) {
    state.theme = theme === 'light' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', state.theme);
    localStorage.setItem('hafarm_theme', state.theme);

    $$('[data-set-theme]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.setTheme === state.theme);
    });

    if (state.telemetry) renderTelemetry(state.telemetry);
    if (state.history.length) renderCharts();
  }

  // ── Tab Navigation ───────────────────────────────────────────────────────
  function setTab(tabName) {
    state.tab = tabName;
    $$('.tab-view').forEach((v) => v.classList.toggle('active', v.id === `view-${tabName}`));
    $$('[data-tab]').forEach((b) => b.classList.toggle('active', b.dataset.tab === tabName));
    if (tabName === 'dualzone' || tabName === 'overview') renderCharts();
    if (tabName === 'audit') fetchAuditAndEvents();
  }

  // ── Authenticated Fetch Helper ───────────────────────────────────────────
  async function apiFetch(url, opts = {}) {
    const headers = { ...(opts.headers || {}) };
    if (state.token) headers['Authorization'] = `Bearer ${state.token}`;
    if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';

    let res = await fetch(url, { ...opts, headers });
    if (res.status === 401 && state.token) {
      // Attempt silent refresh via HttpOnly cookie
      const ref = await fetch('/api/auth/refresh', { method: 'POST' });
      if (ref.ok) {
        const data = await ref.json();
        state.token = data.accessToken;
        state.user = data.user;
        sessionStorage.setItem('hafarm_token', state.token);
        sessionStorage.setItem('hafarm_user', JSON.stringify(state.user));
        headers['Authorization'] = `Bearer ${state.token}`;
        res = await fetch(url, { ...opts, headers });
      } else {
        logoutLocal();
      }
    }
    return res;
  }

  // ── Auth Flow ────────────────────────────────────────────────────────────
  function applyUserUI() {
    if (!state.user) return;
    const name = state.user.fullName || state.user.email;
    const initials = name
      .split(' ')
      .map((w) => w[0])
      .slice(-2)
      .join('')
      .toUpperCase();

    $('#greeting-title').textContent = `Good afternoon, ${name}`;
    $('#top-user-name').textContent = name;
    $('#top-user-role').textContent = `${state.user.role} • esp32-01`;
    $('#top-avatar').textContent = initials;
    $('#side-user-name').textContent = name;
    $('#side-user-role').textContent = state.user.role;

    // RBAC: Viewer cannot send commands or calibrations
    const isReadOnly = state.user.role === 'VIEWER';
    $$('[data-action], [data-cal], [data-sim], #btn-cal-volt, #btn-gauge-action').forEach((btn) => {
      btn.disabled = isReadOnly;
      if (isReadOnly) btn.title = 'Quyền VIEWER chỉ được phép xem dữ liệu';
    });
  }

  function logoutLocal() {
    if (state.ws) {
      state.ws.close();
      state.ws = null;
    }
    state.token = '';
    state.user = null;
    sessionStorage.removeItem('hafarm_token');
    sessionStorage.removeItem('hafarm_user');
    $('#auth-overlay').classList.remove('hidden');
  }

  async function doLogout() {
    await fetch('/api/auth/logout', { method: 'POST' }).catch(() => {});
    logoutLocal();
  }

  async function handleLoginSubmit(e) {
    e.preventDefault();
    const email = $('#login-email').value.trim();
    const password = $('#login-password').value;
    const errEl = $('#login-error');
    errEl.classList.add('hidden');
    $('#login-submit').disabled = true;

    try {
      const res = await fetch('/api/auth/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email, password }),
      });
      const data = await res.json();
      if (!res.ok) {
        errEl.textContent = data.message || 'Đăng nhập thất bại';
        errEl.classList.remove('hidden');
        return;
      }
      state.token = data.accessToken;
      state.user = data.user;
      sessionStorage.setItem('hafarm_token', state.token);
      sessionStorage.setItem('hafarm_user', JSON.stringify(state.user));
      $('#auth-overlay').classList.add('hidden');
      await bootstrapDashboard();
      toast(`Chào mừng ${data.user.fullName} (${data.user.role})`, 'ok');
    } catch (err) {
      errEl.textContent = 'Không thể kết nối Backend';
      errEl.classList.remove('hidden');
    } finally {
      $('#login-submit').disabled = false;
    }
  }

  // ── Data Bootstrap & WebSocket ───────────────────────────────────────────
  async function bootstrapDashboard() {
    applyUserUI();
    await Promise.all([fetchState(), fetchHistory(state.historyRange), fetchAuditAndEvents()]);
    connectWebSocket();
  }

  async function fetchState() {
    const res = await apiFetch('/api/devices/esp32-01/state');
    if (res.ok) {
      const data = await res.json();
      state.mode = data.mode || 'sim';
      state.mqttBroker = data.mqttBroker || null;
      state.mqttConnected = Boolean(data.mqttConnected);
      state.lanIps = data.lanIps || [];
      state.espPeer = data.espPeer || null;
      state.telemetry = data.telemetry;
      renderTelemetry(data.telemetry);
    }
  }

  async function fetchHistory(range) {
    state.historyRange = range;
    const res = await apiFetch(`/api/devices/esp32-01/history?range=${range}`);
    if (res.ok) {
      const data = await res.json();
      state.history = data.items || [];
      renderCharts();
    }
  }

  async function fetchAuditAndEvents() {
    const [aRes, fRes] = await Promise.all([
      apiFetch('/api/devices/esp32-01/audit'),
      apiFetch('/api/devices/esp32-01/fsm-events'),
    ]);
    if (aRes.ok) {
      const d = await aRes.json();
      state.audit = d.items || [];
      $('#side-audit-count').textContent = String(state.audit.length);
      renderAuditTables();
    }
    if (fRes.ok) {
      const d = await fRes.json();
      state.fsmEvents = d.items || [];
      renderFsmEvents();
    }
  }

  function connectWebSocket() {
    if (state.ws) state.ws.close();
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const url = `${proto}//${location.host}/ws/realtime?token=${encodeURIComponent(state.token)}`;
    const ws = new WebSocket(url);
    state.ws = ws;

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'telemetry') {
          state.telemetry = msg.data;
          renderTelemetry(msg.data);
          // Append live point periodically to history chart
          if (state.history.length && msg.data.ts - state.history[state.history.length - 1].time >= 10) {
            state.history.push({
              time: msg.data.ts,
              dht1_t: msg.data.mega.dht1[0],
              esp_t: msg.data.espRef.temp,
              soil_bal: msg.data.mega.soilBal,
            });
            if (state.history.length > 60) state.history.shift();
            renderCharts();
          }
        } else if (msg.type === 'ack') {
          fetchAuditAndEvents();
        } else if (msg.type === 'fsm_event') {
          fetchAuditAndEvents();
          toast(`FSM chuyển ${msg.data.from_state} → ${msg.data.to_state} (${msg.data.reason})`, 'info');
        }
      } catch (_) {}
    };

    ws.onclose = () => {
      if (state.token) setTimeout(connectWebSocket, 3000);
    };
  }

  // ── Render Real-Time Telemetry ───────────────────────────────────────────
  function renderTelemetry(t) {
    if (!t) return;
    const m1 = t.nodes.m1;
    const m2 = t.nodes.m2;
    const mega = t.mega;
    const esp = t.espRef;
    const diff = t.diff;
    const rel = t.relays;
    const wifi = t.wifi || { ssid: 'TMH', rssi: -54, online: true };

    // System Health Score calculation
    const healthScore = Math.max(
      0,
      Math.min(
        100,
        (m1.hp * 0.45 + m2.hp * 0.45 + (mega.soilOutlier ? 0 : 5) + (diff.warn ? 0 : 5))
      )
    );

    // Header & Sidebar network readouts
    const isReal = state.mode === 'mqtt' || state.mode === 'broker';
    const lanHint = state.lanIps.length ? `${state.lanIps[0]}:1883` : '1883';
    $('#hdr-health').textContent = `${healthScore.toFixed(1)}%`;
    $('#hdr-active').textContent = !wifi.online && isReal ? 'WAITING ESP32' : (t.fsm === 'EMERGENCY' ? 'STOPPED' : `M${t.active} ${t.lock ? 'LOCK' : 'PRI'}`);
    $('#top-net-text').textContent = isReal
      ? (wifi.online ? `ESP32 REAL • ${wifi.ssid} • ${wifi.rssi} dBm` : `BROKER ${lanHint} • Chờ ESP32-S3`)
      : `SIM • ${wifi.ssid} • ${wifi.rssi} dBm`;
    $('#side-mqtt-label').textContent = isReal
      ? (wifi.online ? `ESP32 Live • ${wifi.ssid}` : `Broker :1883 (Chờ ESP32)`)
      : `Sim Twin • ${wifi.ssid}`;
    $('#side-mqtt-dot').className = `dot ${wifi.online ? 'online' : 'fail'}`;
    $('#side-rssi-text').textContent = isReal && !wifi.online
      ? `Trỏ ESP32 tới ${lanHint}`
      : `RSSI ${wifi.rssi} dBm • UART 38.4k`;

    // 5 FSM State Tiles
    $$('.fsm-tile').forEach((tile) => {
      tile.classList.toggle('active', tile.dataset.fsm === t.fsm);
    });
    if (t.fsm === 'RECOVERY' && t.recoverySec > 0) {
      $('#fsm-badge-RECOVERY').textContent = `${t.recoverySec}s`;
      $('#fsm-recovery-sub').textContent = `Giữ ổn định ${t.recoverySec}s`;
    } else {
      $('#fsm-badge-RECOVERY').textContent = '10s';
      $('#fsm-recovery-sub').textContent = 'Hold Stability';
    }

    // Master Control Card
    $('#ctrl-main-stat').textContent =
      t.fsm === 'EMERGENCY' ? 'EMERGENCY' : t.lock ? 'M2 LOCK' : `M${t.active} AUTO`;
    const lockPill = $('#ctrl-mode-pill');
    lockPill.textContent = t.fsm === 'EMERGENCY' ? 'Relays OFF' : t.lock ? 'Lock: M2' : 'Auto Standby';
    lockPill.className = `delta-pill ${t.fsm === 'EMERGENCY' ? 'danger' : t.lock ? 'warn' : 'ok'}`;

    const stopBtn = $('#btn-stop-resume');
    const emgSideBtn = $('#si-emg-btn');
    if (t.fsm === 'EMERGENCY') {
      stopBtn.dataset.action = 'RESUME';
      stopBtn.classList.add('resume-mode');
      stopBtn.querySelector('.btn-label').textContent = 'RESUME';
      emgSideBtn.dataset.action = 'RESUME';
      emgSideBtn.textContent = 'RESUME';
    } else {
      stopBtn.dataset.action = 'STOP';
      stopBtn.classList.remove('resume-mode');
      stopBtn.querySelector('.btn-label').textContent = 'STOP';
      emgSideBtn.dataset.action = 'STOP';
      emgSideBtn.textContent = 'STOP';
    }

    // 3 Mini Hardware Node Cards
    $('#mini-esp-rssi').textContent = `${wifi.rssi} dBm`;
    $('#mini-m1-role').textContent = m1.role;
    $('#mini-m1-hp').textContent = `${m1.hp}%`;
    $('#mini-m1-meta').textContent = `${m1.rtt}ms • CRC ${m1.crc}`;
    $('#mini-m1-status').textContent = m1.alive ? (m1.role === 'PRI' ? 'Active' : 'Standby') : 'Offline';
    $('#mini-m1-status').className = `status-tag ${m1.alive ? (m1.role === 'PRI' ? 'ok' : 'info') : 'danger'}`;

    $('#mini-m2-role').textContent = m2.role;
    $('#mini-m2-hp').textContent = `${m2.hp}%`;
    $('#mini-m2-meta').textContent = `${m2.rtt}ms • CRC ${m2.crc}`;
    $('#mini-m2-status').textContent = m2.alive ? (m2.role === 'PRI' ? 'Active' : 'Standby') : 'Offline';
    $('#mini-m2-status').className = `status-tag ${m2.alive ? (m2.role === 'PRI' ? 'ok' : 'info') : 'danger'}`;

    // Sidebar alert badge
    const hasAlert = t.fsm !== 'NORMAL' || mega.soilOutlier || diff.warn;
    $('#side-alert-badge').classList.toggle('hidden', !hasAlert);

    // 2×2 Kalman KPI Grid
    $('#kpi-soil').textContent = `${mega.soilBal}%`;
    $('#kpi-pump-pill').textContent = `Bơm: ${rel.pump ? 'ON' : 'OFF'}`;
    $('#kpi-ph').textContent = `${mega.ph.toFixed(2)}${mega.phCal ? '*' : ''}`;
    $('#kpi-ph-cal').textContent = mega.phCal ? 'Đã hiệu chuẩn' : 'Chưa hiệu chuẩn';
    $('#kpi-ph-cal').className = `kpi-pill ${mega.phCal ? 'ok' : 'warn'}`;

    const avgTemp = ((mega.dht1[0] + mega.dht2[0]) / 2).toFixed(1);
    const avgHum = ((mega.dht1[1] + mega.dht2[1]) / 2).toFixed(1);
    $('#kpi-air').textContent = `${avgTemp}°C`;
    $('#kpi-hum').textContent = `${avgHum}% RH`;
    $('#kpi-lux').textContent = `${mega.lux} lx`;
    $('#kpi-volt').textContent = `${mega.volt.toFixed(2)}V`;
    $('#kpi-lamp-pill').textContent = `Đèn: ${rel.lamp ? 'ON' : 'OFF'}`;
    $('#kpi-lamp-pill').className = `kpi-pill ${rel.lamp ? 'warn' : ''}`;

    // Dual-zone diff pills
    $('#diff-t-chip').textContent = `ΔT ${diff.t >= 0 ? '+' : ''}${diff.t.toFixed(1)}°C`;
    $('#diff-h-chip').textContent = `ΔH ${diff.h >= 0 ? '+' : ''}${diff.h.toFixed(1)}%`;
    $('#diff-lux-chip').textContent = `ΔLux ${diff.lux >= 0 ? '+' : ''}${Math.round(diff.lux)}`;
    $('#diff-warn-chip').textContent = diff.warn ? 'Cảnh báo lệch vùng' : 'Đồng bộ tốt';
    $('#diff-warn-chip').className = `diff-chip ${diff.warn ? 'warn' : 'ok'}`;

    // Soil 3-Probe Balance
    const [s0, s1, s2] = mega.soil;
    $('#probe-val-0').textContent = `${s0}%`;
    $('#probe-val-1').textContent = `${s1}%`;
    $('#probe-val-2').textContent = `${s2}%`;
    $('#probe-fill-0').style.width = `${s0}%`;
    $('#probe-fill-1').style.width = `${s1}%`;
    $('#probe-fill-2').style.width = `${s2}%`;
    $('#probe-fill-2').classList.toggle('outlier', mega.soilOutlier);

    const totalBar = Math.max(1, s0 + s1 + s2);
    const fillScale = Math.min(92, (totalBar / 300) * 100);
    $('#bar-seg-0').style.width = `${(s0 / totalBar) * fillScale}%`;
    $('#bar-seg-1').style.width = `${(s1 / totalBar) * fillScale}%`;
    $('#bar-seg-2').style.width = `${(s2 / totalBar) * fillScale}%`;
    $('#bar-seg-2').classList.toggle('outlier', mega.soilOutlier);

    $('#soil-avg-label').textContent = `${mega.soilBal}%`;
    const outBadge = $('#soil-outlier-badge');
    outBadge.textContent = mega.soilOutlier ? 'Outlier > 20%' : 'Cân bằng';
    outBadge.className = `status-tag ${mega.soilOutlier ? 'warn' : 'ok'}`;

    // Right Floating Gauge & Stack
    window.HaFarmCharts.renderHealthGauge($('#health-gauge-container'), healthScore, state.theme === 'dark');
    $('#gl-m1').textContent = `${m1.hp}%`;
    $('#gl-m2').textContent = `${m2.hp}%`;
    $('#gl-soil').textContent = mega.soilOutlier ? 'Outlier!' : `${mega.soilBal}%`;
    $('#gl-diff').textContent = `Δ${Math.abs(diff.t).toFixed(1)}°C`;
    $('#gl-rssi').textContent = `${wifi.rssi} dBm`;

    $('#si-m1-sub').textContent = `${m1.role} • RTT ${m1.rtt}ms • CRC ${m1.crc}`;
    $('#si-m1-bar').style.width = `${m1.hp}%`;
    $('#si-m2-sub').textContent = `${m2.role} • RTT ${m2.rtt}ms • CRC ${m2.crc}`;
    $('#si-m2-bar').style.width = `${m2.hp}%`;
    $('#si-emg-sub').textContent = `Bơm: ${rel.pump ? 'ON' : 'OFF'} • Đèn: ${rel.lamp ? 'ON' : 'OFF'}`;

    // Calibration live readouts
    $('#cal-soil-live').textContent = `A0: ${s0}% • A1: ${s1}% • A2: ${s2}% (TB: ${mega.soilBal}%)`;
    $('#cal-ph-live').textContent = `Hiện tại: pH ${mega.ph.toFixed(2)} • ${mega.phCal ? 'ATC Calibrated' : 'Uncalibrated'}`;
    $('#cal-volt-live').textContent = `Nguồn đo: ${mega.volt.toFixed(2)}V • DHT1/2: ${mega.dht1[0]}°C / ${mega.dht2[0]}°C`;

    // Dual-zone tab readouts
    $('#dz-mega-active').textContent = `Active: Mega ${t.active}`;
    $('#dz-dht1').textContent = `${mega.dht1[0]}°C / ${mega.dht1[1]}%`;
    $('#dz-dht2').textContent = `${mega.dht2[0]}°C / ${mega.dht2[1]}%`;
    $('#dz-mlux').textContent = `${mega.lux} lx`;
    $('#dz-msoil').textContent = `${mega.soilBal}%`;
    $('#dz-espt').textContent = `${esp.temp}°C`;
    $('#dz-esph').textContent = `${esp.hum}%`;
    $('#dz-esplux').textContent = `${esp.lux} lx`;
    $('#dz-warn').textContent = diff.warn ? 'Cảnh báo lệch vùng!' : 'Bình thường';

    // Hardware tab readouts
    $('#hw-rssi').textContent = `${wifi.rssi} dBm`;
    $('#hw-m1-hp').textContent = `${m1.hp}%`;
    $('#hw-m1-rtt').textContent = `${m1.rtt} ms`;
    $('#hw-m1-crc').textContent = String(m1.crc);
    $('#hw-m1-err').textContent = String(m1.err);
    $('#hw-m1-badge').textContent = m1.alive ? m1.role : 'OFFLINE';
    $('#hw-m2-hp').textContent = `${m2.hp}%`;
    $('#hw-m2-rtt').textContent = `${m2.rtt} ms`;
    $('#hw-m2-crc').textContent = String(m2.crc);
    $('#hw-m2-err').textContent = String(m2.err);
    $('#hw-m2-badge').textContent = m2.alive ? m2.role : 'OFFLINE';
  }

  function renderCharts() {
    window.HaFarmCharts.renderDualZoneChart($('#dualzone-chart-container'), state.history, state.theme);
    window.HaFarmCharts.renderDualZoneChart($('#dz-detail-chart'), state.history, 'dark');
  }

  // ── Audit & FSM Tables ───────────────────────────────────────────────────
  function fmtTime(epochSec) {
    const d = new Date(epochSec * 1000);
    return d.toLocaleTimeString('vi-VN', { hour12: false }) + ' ' + d.toLocaleDateString('vi-VN');
  }

  function renderAuditTables() {
    const q1 = ($('#overview-audit-search').value || '').toLowerCase();
    const overviewRows = state.audit
      .filter((r) => !q1 || r.cmd_id.toLowerCase().includes(q1) || r.action.toLowerCase().includes(q1))
      .slice(0, 6);

    $('#overview-audit-tbody').innerHTML = overviewRows
      .map(
        (r) => `
        <tr>
          <td class="tabular"><span class="code-tag">${r.cmd_id}</span></td>
          <td><strong>${r.action}</strong></td>
          <td class="tabular">T:${r.target}${r.val_x100 ? ` (${(r.val_x100 / 100).toFixed(2)})` : ''}</td>
          <td><span class="dot ${r.ack_ok ? 'ok' : 'fail'}"></span> ${r.ack_ok ? 'OK' : 'FAIL'}</td>
          <td class="tabular">${r.latency_ms}ms</td>
          <td class="tabular">${fmtTime(r.created_at)}</td>
        </tr>`
      )
      .join('');

    const q2 = ($('#full-audit-search').value || '').toLowerCase();
    const f2 = $('#full-audit-filter').value || 'ALL';
    const fullRows = state.audit.filter((r) => {
      if (f2 === 'OK' && !r.ack_ok) return false;
      if (f2 === 'FAIL' && r.ack_ok) return false;
      if (!q2) return true;
      return (
        r.cmd_id.toLowerCase().includes(q2) ||
        r.action.toLowerCase().includes(q2) ||
        (r.user_email || '').toLowerCase().includes(q2)
      );
    });

    $('#full-audit-tbody').innerHTML = fullRows
      .map(
        (r) => `
        <tr>
          <td class="tabular"><span class="code-tag">${r.cmd_id}</span></td>
          <td>${r.user_email || 'system'}</td>
          <td><strong>${r.action}</strong></td>
          <td class="tabular">target=${r.target}${r.val_x100 ? `, val=${r.val_x100}` : ''}</td>
          <td><span class="dot ${r.ack_ok ? 'ok' : 'fail'}"></span> ${r.ack_ok ? 'OK' : 'FAIL'}</td>
          <td><span class="code-tag">${r.ack_reason || '-'}</span></td>
          <td class="tabular">${r.latency_ms} ms</td>
          <td class="tabular">${fmtTime(r.created_at)}</td>
        </tr>`
      )
      .join('');
  }

  function renderFsmEvents() {
    $('#fsm-events-tbody').innerHTML = state.fsmEvents
      .map(
        (e) => `
        <tr>
          <td class="tabular">${fmtTime(e.time)}</td>
          <td><span class="code-tag">${e.from_state || '-'}</span></td>
          <td><strong>${e.to_state}</strong></td>
          <td>${e.reason || '-'}</td>
          <td class="tabular">${e.m1_hp}%</td>
          <td class="tabular">${e.m2_hp}%</td>
        </tr>`
      )
      .join('');
  }

  // ── Command Execution (2-Phase Confirmation + Pending ACK) ───────────────
  const CONFIRM_REQUIRED = new Set(['STOP', 'SET_M2', 'CAL_RESET']);

  function requestCommand(action, target = 0, val_x100 = 0, triggerBtn = null) {
    if (state.user && state.user.role === 'VIEWER') {
      toast('Tài khoản VIEWER không có quyền gửi lệnh điều khiển', 'err');
      return;
    }

    if (CONFIRM_REQUIRED.has(action)) {
      state.pendingModalAction = { action, target, val_x100, triggerBtn };
      const descriptions = {
        STOP: 'Dừng khẩn cấp (EMERGENCY): Ngắt ngay toàn bộ relay Bơm & Đèn trên phần cứng ESP32-S3.',
        SET_M2: 'Ép chuyển quyền sang Mega 2 (M2 LOCK) với trễ an toàn Break-Before-Make 100ms.',
        CAL_RESET: 'Khôi phục toàn bộ EEPROM hiệu chuẩn & bộ lọc Kalman về mặc định nhà sản xuất.',
      };
      $('#modal-title').textContent = `Xác nhận gửi lệnh ${action}`;
      $('#modal-desc').textContent = descriptions[action] || `Gửi lệnh ${action} xuống esp32-01.`;
      $('#modal-payload').textContent = JSON.stringify(
        {
          topic: 'ha-farm/esp32-01/cmd',
          action,
          target,
          val_x100,
          signing: 'HMAC-SHA256(cmdId|ts|action|target|val_x100)',
        },
        null,
        2
      );
      $('#confirm-modal').classList.remove('hidden');
      return;
    }

    executeCommand(action, target, val_x100, triggerBtn);
  }

  async function executeCommand(action, target, val_x100, triggerBtn) {
    const origText = triggerBtn ? triggerBtn.innerHTML : null;
    if (triggerBtn) {
      triggerBtn.disabled = true;
      triggerBtn.textContent = 'Pending ACK...';
    }

    try {
      const res = await apiFetch('/api/devices/esp32-01/command', {
        method: 'POST',
        body: JSON.stringify({ action, target, val_x100 }),
      });
      const data = await res.json();
      if (res.ok && data.ack && data.ack.ok) {
        toast(`ACK OK [${action}] (${data.ack.reason}) • ${data.latencyMs}ms`, 'ok');
      } else {
        toast(`Lệnh ${action} bị từ chối: ${data.message || data.ack?.reason || data.error}`, 'err');
      }
      await fetchAuditAndEvents();
    } catch (err) {
      toast(`Lỗi gửi lệnh ${action}`, 'err');
    } finally {
      if (triggerBtn && origText !== null) {
        triggerBtn.innerHTML = origText;
        triggerBtn.disabled = state.user?.role === 'VIEWER';
      }
    }
  }

  async function runSimulation(scenario) {
    const res = await apiFetch('/api/devices/esp32-01/simulate', {
      method: 'POST',
      body: JSON.stringify({ scenario }),
    });
    if (res.ok) {
      const d = await res.json();
      toast(`Đã kích hoạt giả lập: ${scenario} (FSM: ${d.fsm})`, 'info');
    } else {
      const d = await res.json().catch(() => ({}));
      toast(d.message || 'Không thể chạy mô phỏng', 'err');
    }
  }

  async function exportCsv() {
    const res = await apiFetch('/api/devices/esp32-01/audit?format=csv');
    if (!res.ok) {
      toast('Xuất CSV thất bại', 'err');
      return;
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = 'ha-farm-audit-esp32-01.csv';
    a.click();
    URL.revokeObjectURL(url);
    toast('Đã tải xuống báo cáo CSV Audit', 'ok');
  }

  // ── Event Listeners ──────────────────────────────────────────────────────
  function bindEvents() {
    // Theme toggle buttons
    $$('[data-set-theme]').forEach((btn) =>
      btn.addEventListener('click', () => setTheme(btn.dataset.setTheme))
    );

    // Tab switching
    $$('[data-tab]').forEach((btn) =>
      btn.addEventListener('click', () => setTab(btn.dataset.tab))
    );
    $$('[data-tab-jump]').forEach((btn) =>
      btn.addEventListener('click', () => setTab(btn.dataset.tabJump))
    );

    // Quick sim jump
    $('#btn-sim-quick').addEventListener('click', () => setTab('hardware'));

    // Auth form & demo autofill
    $('#login-form').addEventListener('submit', handleLoginSubmit);
    $$('.demo-pill').forEach((btn) =>
      btn.addEventListener('click', () => {
        $('#login-email').value = btn.dataset.email;
        $('#login-password').value = btn.dataset.pass;
      })
    );
    $('#btn-logout-top').addEventListener('click', doLogout);
    $('#btn-logout-rail').addEventListener('click', doLogout);
    $('#btn-logout-side').addEventListener('click', doLogout);

    // Hardware control actions
    $$('[data-action]').forEach((btn) =>
      btn.addEventListener('click', () => requestCommand(btn.dataset.action, 0, 0, btn))
    );
    $('#btn-gauge-action').addEventListener('click', (e) => requestCommand('SET_M1', 0, 0, e.currentTarget));

    // Calibration target selector & buttons
    $$('#cal-target-toggle .seg-btn').forEach((btn) =>
      btn.addEventListener('click', () => {
        state.calTarget = Number(btn.dataset.target);
        $$('#cal-target-toggle .seg-btn').forEach((b) => b.classList.toggle('active', b === btn));
      })
    );
    $$('[data-cal]').forEach((btn) =>
      btn.addEventListener('click', () => requestCommand(btn.dataset.cal, state.calTarget, 0, btn))
    );
    $('#btn-cal-volt').addEventListener('click', (e) => {
      const v = parseFloat($('#cal-volt-input').value);
      if (isNaN(v) || v < 5 || v > 24) {
        toast('Điện áp hiệu chuẩn phải nằm trong khoảng 5.00V - 24.00V', 'err');
        return;
      }
      requestCommand('CAL_VOLT', state.calTarget, Math.round(v * 100), e.currentTarget);
    });

    // Chart range toggles
    $$('#chart-range-toggle .seg-btn, #dz-range-toggle .seg-btn').forEach((btn) =>
      btn.addEventListener('click', () => {
        const range = btn.dataset.range;
        $$('#chart-range-toggle .seg-btn, #dz-range-toggle .seg-btn').forEach((b) =>
          b.classList.toggle('active', b.dataset.range === range)
        );
        fetchHistory(range);
      })
    );

    // Simulation Lab buttons
    $$('[data-sim]').forEach((btn) =>
      btn.addEventListener('click', () => runSimulation(btn.dataset.sim))
    );

    // Search, Filter, Export CSV
    $('#overview-audit-search').addEventListener('input', renderAuditTables);
    $('#full-audit-search').addEventListener('input', renderAuditTables);
    $('#full-audit-filter').addEventListener('change', renderAuditTables);
    $('#btn-export-csv-mini').addEventListener('click', exportCsv);
    $('#btn-export-csv-full').addEventListener('click', exportCsv);

    // 2-Phase Confirmation Modal
    $('#modal-cancel').addEventListener('click', () => {
      state.pendingModalAction = null;
      $('#confirm-modal').classList.add('hidden');
    });
    $('#modal-confirm').addEventListener('click', () => {
      const p = state.pendingModalAction;
      state.pendingModalAction = null;
      $('#confirm-modal').classList.add('hidden');
      if (p) executeCommand(p.action, p.target, p.val_x100, p.triggerBtn);
    });
  }

  // ── Init ─────────────────────────────────────────────────────────────────
  async function init() {
    setTheme(state.theme);
    bindEvents();

    if (state.token && state.user) {
      $('#auth-overlay').classList.add('hidden');
      await bootstrapDashboard();
    } else {
      // Auto-login as default Admin for instant live demo experience, while allowing logout & RBAC switching
      $('#auth-overlay').classList.remove('hidden');
    }
  }

  init();
})();
