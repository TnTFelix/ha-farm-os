/**
 * HA-FARM OS — Client-Side 3-Chip Simulation Adapter (GitHub Pages / Static Demo Mode)
 * Automatically activates ONLY when hosted on a static host (e.g. *.github.io, *.pages.dev)
 * or when ?demo=1 is passed in the URL. Leaves real aiohttp backend mode completely untouched.
 */
(function () {
  const host = window.location.hostname || '';
  const params = new URLSearchParams(window.location.search);
  const isStaticHost =
    host.endsWith('.github.io') ||
    host.endsWith('.pages.dev') ||
    host.endsWith('.netlify.app') ||
    host.endsWith('.vercel.app') ||
    params.get('demo') === '1';

  if (!isStaticHost) {
    return;
  }

  window.HAFARM_DEMO = true;

  const USERS = {
    'admin@hafarm.local': {
      id: 'u-admin',
      email: 'admin@hafarm.local',
      password: 'Admin@123',
      fullName: 'Nguyen Minh Quan',
      role: 'ADMIN',
    },
    'operator@hafarm.local': {
      id: 'u-operator',
      email: 'operator@hafarm.local',
      password: 'Operator@123',
      fullName: 'Tran Gia Huy',
      role: 'OPERATOR',
    },
    'viewer@hafarm.local': {
      id: 'u-viewer',
      email: 'viewer@hafarm.local',
      password: 'Viewer@123',
      fullName: 'Le Thu Ha',
      role: 'VIEWER',
    },
  };

  const SWITCH_ACTIONS = new Set(['SET_M1', 'SET_M2', 'STOP', 'RESUME']);
  const ALL_ACTIONS = new Set([
    'SET_M1', 'SET_M2', 'STOP', 'RESUME',
    'SOIL_DRY', 'SOIL_WET', 'BAL_SOIL', 'BAL_DHT',
    'CAL_PH7', 'CAL_PH686', 'CAL_PH4', 'CAL_PH9',
    'CAL_VOLT', 'CAL_RESET',
  ]);

  const nowSec = () => Math.floor(Date.now() / 1000);
  const rand = (min, max) => min + Math.random() * (max - min);
  const randInt = (min, max) => Math.floor(rand(min, max + 1));

  // Simulated 3-Chip Hardware Twin state
  const twin = {
    deviceId: 'esp32-01',
    online: true,
    wifiSsid: 'TMH',
    rssi: -54,
    fsm: 'NORMAL',
    active: 1,
    lock: false,
    recoveryRemaining: 0,
    m1: { alive: true, role: 'PRI', hp: 97, rtt: 8, err: 0, crc: 0 },
    m2: { alive: true, role: 'BKP', hp: 100, rtt: 7, err: 0, crc: 0 },
    pump: true,
    lamp: false,
    tick: 0,
    soilOffsets: [0, 0, 0],
    soilOutlierForced: false,
    dhtOffset: 0.0,
    phCal: true,
    phVal: 6.82,
    voltVal: 12.14,
    soilBase: 39.0,
    tempBase: 28.4,
    humBase: 71.0,
    luxBase: 340,
    lastSwitchAt: 0,
    cmdSeq: 100,
  };

  const initTs = nowSec();
  const auditLog = [
    {
      cmd_id: 'cmd-20261223-0004',
      created_at: initTs - 600,
      device_id: 'esp32-01',
      user_email: 'admin@hafarm.local',
      action: 'SET_M1',
      target: 0,
      val_x100: 0,
      ack_ok: 1,
      ack_reason: 'MODE_M1_AUTO',
      latency_ms: 28,
    },
    {
      cmd_id: 'cmd-20261223-0003',
      created_at: initTs - 2100,
      device_id: 'esp32-01',
      user_email: 'admin@hafarm.local',
      action: 'CAL_VOLT',
      target: 1,
      val_x100: 1200,
      ack_ok: 1,
      ack_reason: 'CAL_FORWARDED',
      latency_ms: 39,
    },
    {
      cmd_id: 'cmd-20261223-0002',
      created_at: initTs - 5400,
      device_id: 'esp32-01',
      user_email: 'admin@hafarm.local',
      action: 'CAL_PH7',
      target: 1,
      val_x100: 0,
      ack_ok: 1,
      ack_reason: 'CAL_FORWARDED',
      latency_ms: 52,
    },
    {
      cmd_id: 'cmd-20261223-0001',
      created_at: initTs - 10800,
      device_id: 'esp32-01',
      user_email: 'admin@hafarm.local',
      action: 'BAL_SOIL',
      target: 3,
      val_x100: 0,
      ack_ok: 1,
      ack_reason: 'CAL_FORWARDED',
      latency_ms: 46,
    },
  ];

  const fsmEvents = [
    {
      time: initTs - 7140,
      device_id: 'esp32-01',
      from_state: 'RECOVERY',
      to_state: 'NORMAL',
      reason: 'M1_STABLE_PROMOTED',
      m1_hp: 97,
      m2_hp: 100,
    },
    {
      time: initTs - 7150,
      device_id: 'esp32-01',
      from_state: 'FAILOVER',
      to_state: 'RECOVERY',
      reason: 'M1_RESTORED_HOLD_10S',
      m1_hp: 92,
      m2_hp: 100,
    },
    {
      time: initTs - 7200,
      device_id: 'esp32-01',
      from_state: 'NORMAL',
      to_state: 'FAILOVER',
      reason: 'M1_HEARTBEAT_TIMEOUT',
      m1_hp: 42,
      m2_hp: 100,
    },
    {
      time: initTs - 14400,
      device_id: 'esp32-01',
      from_state: 'BOOT',
      to_state: 'NORMAL',
      reason: 'UART_SYNC_OK_M1_PRI',
      m1_hp: 98,
      m2_hp: 100,
    },
  ];

  function buildHistory(range) {
    const count = range === '7d' ? 56 : 48;
    const stepSec = range === '7d' ? 10800 : 1800;
    const endTs = nowSec();
    const items = [];
    for (let i = count; i > 0; i--) {
      const ts = endTs - i * stepSec;
      const phase = ((count - i) / count) * Math.PI * 2;
      const baseT = 27.5 + 2.4 * Math.sin(phase);
      const dht1T = Number((baseT + Math.sin(i * 1.7) * 0.2).toFixed(1));
      const espT = Number((baseT - 0.3 + Math.cos(i * 1.3) * 0.2).toFixed(1));
      const soilBal = Math.round(46 + 8 * Math.cos(phase * 1.3));
      items.push({ time: ts, dht1_t: dht1T, esp_t: espT, soil_bal: soilBal });
    }
    return items;
  }

  function buildTelemetry() {
    const now = nowSec();
    const wave = Math.sin(twin.tick * 0.08);
    const wave2 = Math.cos(twin.tick * 0.05);

    if (twin.fsm === 'EMERGENCY') {
      twin.pump = false;
      twin.lamp = false;
    } else {
      if (twin.soilBase < 40) twin.pump = true;
      else if (twin.soilBase > 58) twin.pump = false;
      twin.soilBase += twin.pump ? 0.35 : -0.22;
      twin.soilBase = Math.max(31.0, Math.min(64.0, twin.soilBase));
    }

    const s0 = Math.max(0, Math.min(100, Math.round(twin.soilBase - 1 + twin.soilOffsets[0] + rand(-0.8, 0.8))));
    const s1 = Math.max(0, Math.min(100, Math.round(twin.soilBase + 1 + twin.soilOffsets[1] + rand(-0.8, 0.8))));
    const s2 = twin.soilOutlierForced
      ? Math.min(98, s0 + 27)
      : Math.max(0, Math.min(100, Math.round(twin.soilBase + twin.soilOffsets[2] + rand(-0.8, 0.8))));

    const soils = [s0, s1, s2];
    const soilSpread = Math.max(...soils) - Math.min(...soils);
    const soilOutlier = soilSpread > 20;
    const soilBal = soilOutlier ? Math.round((s0 + s1) / 2) : Math.round((s0 + s1 + s2) / 3);

    const dht1T = Number((twin.tempBase + 0.35 * wave + twin.dhtOffset + rand(-0.08, 0.08)).toFixed(1));
    const dht1H = Number((twin.humBase - 1.1 * wave + rand(-0.2, 0.2)).toFixed(1));
    const dht2T = Number((twin.tempBase + 0.15 + 0.35 * wave + rand(-0.08, 0.08)).toFixed(1));
    const dht2H = Number((twin.humBase - 0.4 - 1.1 * wave + rand(-0.2, 0.2)).toFixed(1));

    const espT = Number((twin.tempBase - 0.3 + 0.3 * wave + rand(-0.06, 0.06)).toFixed(1));
    const espH = Number((twin.humBase - 1.5 - 1.0 * wave + rand(-0.2, 0.2)).toFixed(1));

    const luxMega = Math.round(twin.luxBase + 45 * wave2 + rand(-6, 6));
    const luxEsp = Math.round(luxMega + 15 + rand(-5, 5));
    if (twin.fsm !== 'EMERGENCY') twin.lamp = luxMega < 310;

    const ph = Number((twin.phVal + 0.03 * wave + rand(-0.01, 0.01)).toFixed(2));
    const volt = Number((twin.voltVal + rand(-0.04, 0.04)).toFixed(2));

    const diffT = Number((((dht1T + dht2T) / 2) - espT).toFixed(2));
    const diffH = Number((((dht1H + dht2H) / 2) - espH).toFixed(2));
    const diffLux = Number((luxMega - luxEsp).toFixed(1));
    const diffWarn = Math.abs(diffT) > 2.0 || Math.abs(diffH) > 8.0 || Math.abs(diffLux) > 80;

    if (twin.m1.alive) {
      twin.m1.rtt = randInt(6, 11);
      twin.m1.hp = Math.max(92, Math.min(100, twin.m1.hp + [-1, 0, 0, 1][randInt(0, 3)]));
    }
    if (twin.m2.alive) {
      twin.m2.rtt = randInt(6, 10);
      twin.m2.hp = Math.max(94, Math.min(100, twin.m2.hp + [-1, 0, 0, 1][randInt(0, 3)]));
    }
    twin.rssi = Math.max(-72, Math.min(-46, twin.rssi + [-1, 0, 0, 1][randInt(0, 3)]));

    return {
      ts: now,
      fsm: twin.fsm,
      active: twin.active,
      lock: twin.lock,
      recoverySec: twin.recoveryRemaining,
      relays: { pump: twin.pump, lamp: twin.lamp },
      mega: {
        dht1: [dht1T, dht1H],
        dht2: [dht2T, dht2H],
        soil: soils,
        soilBal,
        soilOutlier,
        ph,
        phCal: twin.phCal,
        volt,
        lux: luxMega,
      },
      espRef: { temp: espT, hum: espH, lux: luxEsp },
      diff: { t: diffT, h: diffH, lux: diffLux, warn: diffWarn },
      nodes: {
        m1: { ...twin.m1 },
        m2: { ...twin.m2 },
      },
      wifi: { ssid: twin.wifiSsid, rssi: twin.rssi, online: twin.online },
    };
  }

  let latestTelemetry = buildTelemetry();
  const wsSockets = new Set();

  function broadcast(type, data) {
    const payload = JSON.stringify({ type, data });
    wsSockets.forEach((ws) => {
      if (ws.readyState === 1 && typeof ws.onmessage === 'function') {
        ws.onmessage({ data: payload });
      }
    });
  }

  function transitionFsm(newState, reason) {
    if (newState === twin.fsm) return;
    const old = twin.fsm;
    twin.fsm = newState;
    const ev = {
      time: nowSec(),
      device_id: twin.deviceId,
      from_state: old,
      to_state: newState,
      reason,
      m1_hp: twin.m1.hp,
      m2_hp: twin.m2.hp,
    };
    fsmEvents.unshift(ev);
    broadcast('fsm_event', ev);
  }

  // 1-second simulation heartbeat
  setInterval(() => {
    twin.tick += 1;
    if (twin.fsm === 'RECOVERY' && twin.m1.alive && !twin.lock) {
      twin.recoveryRemaining = Math.max(0, twin.recoveryRemaining - 1);
      if (twin.recoveryRemaining === 0) {
        twin.active = 1;
        twin.m1.role = 'PRI';
        twin.m2.role = twin.m2.alive ? 'BKP' : 'OFF';
        transitionFsm('NORMAL', 'M1_RECOVERY_10S_COMPLETE');
      }
    }
    latestTelemetry = buildTelemetry();
    if (twin.online) broadcast('telemetry', latestTelemetry);
  }, 1000);

  function jsonResp(data, status = 200) {
    return new Response(JSON.stringify(data), {
      status,
      headers: { 'Content-Type': 'application/json' },
    });
  }

  function currentUserFromAuth(opts) {
    const headers = (opts && opts.headers) || {};
    const auth = headers.Authorization || headers.authorization || sessionStorage.getItem('hafarm_token') || '';
    const token = auth.replace(/^Bearer\s+/i, '');
    if (token.startsWith('demo:')) {
      const email = token.slice(5);
      if (USERS[email]) return USERS[email];
    }
    try {
      const u = JSON.parse(sessionStorage.getItem('hafarm_user') || 'null');
      if (u && USERS[u.email]) return USERS[u.email];
    } catch (_) {}
    return null;
  }

  function csvExport() {
    const header = 'cmd_id,created_at,device_id,user_email,action,target,val_x100,ack_ok,ack_reason,latency_ms';
    const rows = auditLog.map((r) =>
      [r.cmd_id, r.created_at, r.device_id, r.user_email, r.action, r.target, r.val_x100, r.ack_ok, r.ack_reason, r.latency_ms].join(',')
    );
    return new Response([header, ...rows].join('\n'), {
      status: 200,
      headers: { 'Content-Type': 'text/csv; charset=utf-8' },
    });
  }

  const origFetch = window.fetch.bind(window);
  window.fetch = async function (input, opts = {}) {
    const rawUrl = typeof input === 'string' ? input : input.url;
    const url = new URL(rawUrl, window.location.origin);
    const path = url.pathname;

    if (!path.startsWith('/api/')) {
      return origFetch(input, opts);
    }

    const method = (opts.method || 'GET').toUpperCase();
    let body = {};
    if (opts.body && typeof opts.body === 'string') {
      try { body = JSON.parse(opts.body); } catch (_) {}
    }

    if (path === '/api/auth/login' && method === 'POST') {
      const email = String(body.email || '').trim().toLowerCase();
      const user = USERS[email];
      if (!user || user.password !== body.password) {
        return jsonResp({ message: 'Email hoặc mật khẩu không đúng (Demo)' }, 401);
      }
      return jsonResp({
        accessToken: `demo:${user.email}`,
        user: { id: user.id, email: user.email, fullName: user.fullName, role: user.role },
      });
    }

    if (path === '/api/auth/refresh' && method === 'POST') {
      const user = currentUserFromAuth(opts);
      if (!user) return jsonResp({ message: 'Chưa đăng nhập' }, 401);
      return jsonResp({
        accessToken: `demo:${user.email}`,
        user: { id: user.id, email: user.email, fullName: user.fullName, role: user.role },
      });
    }

    if (path === '/api/auth/logout' && method === 'POST') {
      return jsonResp({ ok: true });
    }

    if (path === '/api/auth/me' && method === 'GET') {
      const user = currentUserFromAuth(opts);
      if (!user) return jsonResp({ message: 'Unauthorized' }, 401);
      return jsonResp({ id: user.id, email: user.email, fullName: user.fullName, role: user.role });
    }

    if (path === '/api/devices/esp32-01/state' && method === 'GET') {
      return jsonResp({
        mode: 'sim',
        mqttBroker: null,
        mqttConnected: true,
        lanIps: [],
        espPeer: null,
        telemetry: latestTelemetry,
      });
    }

    if (path === '/api/devices/esp32-01/history' && method === 'GET') {
      const range = url.searchParams.get('range') || '24h';
      return jsonResp({ items: buildHistory(range) });
    }

    if (path === '/api/devices/esp32-01/audit' && method === 'GET') {
      if (url.searchParams.get('format') === 'csv') return csvExport();
      return jsonResp({ items: auditLog.slice(0, 100) });
    }

    if (path === '/api/devices/esp32-01/fsm-events' && method === 'GET') {
      return jsonResp({ items: fsmEvents.slice(0, 100) });
    }

    if (path === '/api/devices/esp32-01/command' && method === 'POST') {
      const user = currentUserFromAuth(opts);
      if (!user) return jsonResp({ message: 'Unauthorized' }, 401);
      if (user.role === 'VIEWER') {
        return jsonResp({ message: 'Quyền VIEWER chỉ được phép xem dữ liệu', error: 'FORBIDDEN' }, 403);
      }

      const action = String(body.action || '');
      const target = Number(body.target || 0);
      const valX100 = Number(body.val_x100 || 0);

      if (!ALL_ACTIONS.has(action)) {
        return jsonResp({ message: 'Lệnh không hợp lệ', error: 'UNKNOWN_ACTION' }, 400);
      }

      const nowMs = Date.now();
      if (SWITCH_ACTIONS.has(action) && nowMs - twin.lastSwitchAt < 2000) {
        return jsonResp({ message: 'Giới hạn 1 lệnh chuyển mạch mỗi 2 giây', error: 'RATE_LIMITED' }, 429);
      }

      const delayMs = SWITCH_ACTIONS.has(action) ? 100 : 60;
      await new Promise((r) => setTimeout(r, delayMs));

      if (SWITCH_ACTIONS.has(action)) twin.lastSwitchAt = nowMs;

      twin.cmdSeq += 1;
      const cmdId = `cmd-demo-${String(twin.cmdSeq).padStart(4, '0')}`;
      let ok = true;
      let reason = 'OK';

      if (action === 'SET_M1') {
        if (!twin.m1.alive) { ok = false; reason = 'M1_OFFLINE'; }
        else {
          twin.lock = false;
          twin.active = 1;
          twin.m1.role = 'PRI';
          twin.m2.role = twin.m2.alive ? 'BKP' : 'OFF';
          twin.recoveryRemaining = 0;
          transitionFsm('NORMAL', 'CMD_SET_M1_AUTO');
          reason = 'MODE_M1_AUTO';
        }
      } else if (action === 'SET_M2') {
        if (!twin.m2.alive) { ok = false; reason = 'M2_OFFLINE'; }
        else {
          twin.lock = true;
          twin.active = 2;
          twin.m1.role = twin.m1.alive ? 'BKP' : 'OFF';
          twin.m2.role = 'PRI';
          twin.recoveryRemaining = 0;
          transitionFsm('FAILOVER', 'CMD_SET_M2_LOCK');
          reason = 'MODE_M2_LOCKED';
        }
      } else if (action === 'STOP') {
        twin.pump = false;
        twin.lamp = false;
        transitionFsm('EMERGENCY', 'CMD_EMERGENCY_STOP');
        reason = 'EMERGENCY_ENGAGED';
      } else if (action === 'RESUME') {
        if (!twin.m1.alive && !twin.m2.alive) { ok = false; reason = 'BOTH_OFFLINE'; }
        else if (twin.m1.alive && !twin.lock) {
          twin.active = 1;
          twin.m1.role = 'PRI';
          twin.m2.role = twin.m2.alive ? 'BKP' : 'OFF';
          transitionFsm('NORMAL', 'CMD_RESUME_NORMAL');
          reason = 'SYSTEM_RESUMED';
        } else {
          twin.active = 2;
          twin.m2.role = 'PRI';
          transitionFsm('FAILOVER', 'CMD_RESUME_M2');
          reason = 'SYSTEM_RESUMED';
        }
      } else {
        if (target === 1 && !twin.m1.alive) { ok = false; reason = 'TARGET_MEGA_OFFLINE'; }
        else if (target === 2 && !twin.m2.alive) { ok = false; reason = 'TARGET_MEGA_OFFLINE'; }
        else if (target === 3 && !twin.m1.alive && !twin.m2.alive) { ok = false; reason = 'BOTH_OFFLINE'; }
        else {
          if (action === 'BAL_SOIL') { twin.soilOffsets = [0, 0, 0]; twin.soilOutlierForced = false; }
          else if (action === 'BAL_DHT') { twin.dhtOffset = 0.0; }
          else if (action === 'CAL_PH7') { twin.phCal = true; twin.phVal = 7.0; }
          else if (action === 'CAL_PH686') { twin.phCal = true; twin.phVal = 6.86; }
          else if (action === 'CAL_PH4' || action === 'CAL_PH9') { twin.phCal = true; }
          else if (action === 'CAL_VOLT' && valX100 > 0) { twin.voltVal = Number((valX100 / 100).toFixed(2)); }
          else if (action === 'CAL_RESET') {
            twin.soilOffsets = [0, 0, 0];
            twin.soilOutlierForced = false;
            twin.dhtOffset = 0.0;
            twin.phCal = false;
            twin.phVal = 6.82;
            twin.voltVal = 12.14;
          }
          reason = 'CAL_FORWARDED';
        }
      }

      const latencyMs = delayMs + randInt(4, 18);
      auditLog.unshift({
        cmd_id: cmdId,
        created_at: nowSec(),
        device_id: twin.deviceId,
        user_email: user.email,
        action,
        target,
        val_x100: valX100,
        ack_ok: ok ? 1 : 0,
        ack_reason: reason,
        latency_ms: latencyMs,
      });

      latestTelemetry = buildTelemetry();
      broadcast('telemetry', latestTelemetry);
      broadcast('ack', { cmdId, ok, reason, ts: nowSec() });

      return jsonResp({ cmdId, ack: { ok, reason }, latencyMs }, ok ? 200 : 400);
    }

    if (path === '/api/devices/esp32-01/simulate' && method === 'POST') {
      const user = currentUserFromAuth(opts);
      if (!user) return jsonResp({ message: 'Unauthorized' }, 401);
      if (user.role === 'VIEWER') {
        return jsonResp({ message: 'Quyền VIEWER không thể chạy mô phỏng sự cố' }, 403);
      }

      const scenario = String(body.scenario || '');
      if (scenario === 'FAIL_M1') {
        twin.m1.alive = false;
        twin.m1.hp = 0;
        twin.m1.rtt = 0;
        twin.m1.err += 3;
        twin.m1.role = 'OFF';
        if (twin.m2.alive) {
          twin.active = 2;
          twin.m2.role = 'PRI';
          transitionFsm('FAILOVER', 'SIM_M1_HEARTBEAT_LOST');
        } else {
          transitionFsm('EMERGENCY', 'SIM_BOTH_MEGA_LOST');
        }
      } else if (scenario === 'RECOVER_M1') {
        twin.m1.alive = true;
        twin.m1.hp = 95;
        twin.m1.rtt = 8;
        if (twin.fsm === 'FAILOVER' && !twin.lock) {
          twin.m1.role = 'BKP';
          twin.recoveryRemaining = 10;
          transitionFsm('RECOVERY', 'SIM_M1_RESTORED_HOLD_10S');
        } else {
          twin.m1.role = 'BKP';
        }
      } else if (scenario === 'ESP_DOWN') {
        transitionFsm('ESP_DOWN', 'SIM_ESP32_WATCHDOG_FAILSAFE');
      } else if (scenario === 'SOIL_OUTLIER') {
        twin.soilOutlierForced = !twin.soilOutlierForced;
      } else if (scenario === 'RESET_SIM') {
        twin.online = true;
        twin.lock = false;
        twin.soilOutlierForced = false;
        twin.m1 = { alive: true, role: 'PRI', hp: 98, rtt: 8, err: 0, crc: 0 };
        twin.m2 = { alive: true, role: 'BKP', hp: 100, rtt: 7, err: 0, crc: 0 };
        twin.active = 1;
        twin.recoveryRemaining = 0;
        transitionFsm('NORMAL', 'SIM_RESET_HEALTHY');
      }

      latestTelemetry = buildTelemetry();
      broadcast('telemetry', latestTelemetry);
      return jsonResp({ ok: true, scenario, fsm: twin.fsm });
    }

    return jsonResp({ message: 'Not found in demo adapter' }, 404);
  };

  // Virtual WebSocket for /ws/realtime
  const OrigWebSocket = window.WebSocket;
  window.WebSocket = function (url, protocols) {
    if (String(url).includes('/ws/realtime')) {
      const fake = {
        readyState: 1,
        onmessage: null,
        onopen: null,
        onclose: null,
        onerror: null,
        send() {},
        close() {
          fake.readyState = 3;
          wsSockets.delete(fake);
        },
      };
      wsSockets.add(fake);
      setTimeout(() => {
        if (fake.readyState === 1 && typeof fake.onopen === 'function') fake.onopen({});
        if (fake.readyState === 1 && typeof fake.onmessage === 'function') {
          fake.onmessage({ data: JSON.stringify({ type: 'telemetry', data: latestTelemetry }) });
        }
      }, 50);
      return fake;
    }
    return new OrigWebSocket(url, protocols);
  };

  // Add subtle banner badge on login card so friends know it's an interactive live demo
  document.addEventListener('DOMContentLoaded', () => {
    const sub = document.querySelector('.auth-brand p');
    if (sub) {
      sub.textContent = '3-Chip Hot Standby & Kalman Telemetry • Interactive Demo';
    }
  });
})();
