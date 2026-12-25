(function () {
  "use strict";
  var REFRESH_MS = 10000;
  var API = "/api/servers";
  var STATS_API = "/api/s44/stats";
  var ROSTER_API = "/api/s44/roster";
  var WS_URL = (location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws";

  var state = {
    servers: [],
    sortKey: null,
    sortAsc: false,
    pingCache: {},
    filterMemo: null,
    totalChart: null, totalVisible: false, totalSpan: "b1h", prefsApplied: false
  };

  var $ = function (sel) { return document.querySelector(sel); };
  var $$ = function (sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); };
  var tbs = $("#rows");

  function pingClass(rtt) {
    if (rtt == null) return "";
    if (rtt < 100) return "ok";
    if (rtt < 200) return "mid";
    return "bad";
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  var ctxPalette = ["#67c23a", "#409eff", "#e6a23c", "#e16b6b", "#9b6bff", "#2ec4b6", "#f284b4", "#8f9bb3", "#b48ead", "#d08770", "#a3be8c", "#ebcb8b"];

  var PREF_KEY = "s44-prefs";
  function loadPrefs() {
    var p = null, stored = null;
    try { stored = localStorage.getItem(PREF_KEY); p = stored ? JSON.parse(stored) : null; } catch (e) { p = null; }
    if (!p) p = {};
    return {
      online: p.online !== undefined ? !!p.online : true,
      nonEmpty: !!p.nonEmpty,
      full: !!p.full,
      pw: !!p.pw,
      q: p.q || "",
      sortKey: p.sortKey || "ping",
      sortAsc: p.sortAsc !== undefined ? !!p.sortAsc : true
    };
  }
  function savePrefs() {
    try {
      localStorage.setItem(PREF_KEY, JSON.stringify({
        online: $("#fltOnline").checked,
        nonEmpty: $("#fltNonEmpty").checked,
        full: $("#fltFull").checked,
        pw: $("#fltPw").checked,
        q: $("#q").value,
        sortKey: state.sortKey,
        sortAsc: state.sortAsc
      }));
    } catch (e) {}
  }

  function activeFilters() {
    return {
      nonEmpty: $("#fltNonEmpty").checked,
      full: $("#fltFull").checked,
      pw: $("#fltPw").checked,
      online: $("#fltOnline").checked,
      q: $("#q").value.trim().toLowerCase()
    };
  }

  function compareServers(a, b) {
    var key = state.sortKey;
    if (!key) return 0;
    var asc = state.sortAsc;
    var va, vb;
    if (key === "players") {
      function tot(x) { return ((x.players || 0) + (x.queue || 0)); }
      va = tot(a); vb = tot(b);
    }
    else if (key === "ping") {
      function v(x) {
        var k1 = x.ip + ":" + (x.game_port || "") + ":" + x.query_port;
        var k2 = x.ip + ":" + x.query_port;
        var r = state.pingCache[k1];
        if (r == null) r = state.pingCache[k2];
        return (r != null) ? r : (x.rtt_srv_ms != null ? x.rtt_srv_ms : 1e9);
      }
      va = v(a); vb = v(b);
    }
    else if (key === "country") {
      function ccv(x) { return ((x.country || countryOf(x.ip)) + "").toLowerCase(); }
      va = ccv(a); vb = ccv(b);
    }
    else { va = (a[key] || "").toString().toLowerCase(); vb = (b[key] || "").toString().toLowerCase(); }
    if (va < vb) return asc ? -1 : 1;
    if (va > vb) return asc ? 1 : -1;
    return 0;
  }

  function buildRows() {
    var f = activeFilters();
    var list = state.servers.slice();
    if (f.q) {
      list = list.filter(function (s) {
        return (s.name || "").toLowerCase().indexOf(f.q) >= 0 ||
               (s.map || "").toLowerCase().indexOf(f.q) >= 0 ||
               (s.ip || "").toLowerCase().indexOf(f.q) >= 0;
      });
    }
    if (f.nonEmpty) list = list.filter(function (s) { return ((s.players||0) + (s.queue||0)) > 0 && s.online; });
    if (f.full) list = list.filter(function (s) { return ((s.players||0) + (s.queue||0)) < s.max_players || !s.online; });
    if (f.pw) list = list.filter(function (s) { return !s.password; });
    if (f.online) list = list.filter(function (s) { return s.online; });

    if (state.sortKey) list.sort(compareServers);

    markup(list);
  }

  function refreshSortArrows() {
    $$("th.c-sort").forEach(function (th) {
      var arr = th.querySelector(".arrow") || (function () {
        var s = document.createElement("span"); s.className = "arrow"; th.appendChild(s); return s;
      })();
      arr.textContent = (th.dataset.key === state.sortKey) ? (state.sortAsc ? "▴" : "▾") : "";
    });
  }

  function markup(list) {
    tbs.innerHTML = "";
    if (list.length === 0) {
      $("#empty").hidden = false;
    } else {
      $("#empty").hidden = true;
    }
    list.forEach(function (s, idx) {
      markupRow(s, idx === list.length - 1);
    });
    reapplyPanel();
  }

  function markupRow(s, last) {
    var upId = s.ip.replace(/\./g, "_") + "_" + (s.game_port || 0) + "_" + s.query_port;
    var totalCount = ((s.players || 0) + (s.queue || 0));
    var pct = s.max_players > 0 ? Math.round(totalCount * 100 / s.max_players) : 0;
    if (pct > 100) pct = 100;   // 进度条封顶, 排队溢出用徽章体现
    var fullCls = (pct >= 100 && s.online) ? " full" : "";
    var pw = s.password ? '<span class="pw-badge">有密码</span>' : "";
    var meta = [s.ip + ":" + s.game_port, s.os || "?", "查询 " + s.query_port];
        if (!s.online) meta = ["离线", "上次更新 " + new Date((s.updated_at || 0) * 1000).toLocaleTimeString()];

    var cachedPing = state.pingCache[s.ip + ":" + (s.game_port || "") + ":" + s.query_port] != null
      ? state.pingCache[s.ip + ":" + (s.game_port || "") + ":" + s.query_port]
      : state.pingCache[s.ip + ":" + s.query_port];
    var pingShow = cachedPing != null ? cachedPing : s.rtt_srv_ms;
    var pingText = pingShow != null ? Math.round(pingShow) + " ms" : "暂无";
    var pingSrc = cachedPing != null
      ? '<span class="' + pingClass(cachedPing) + '">' + pingText + '</span><span class="test" data-ip="' + esc(s.ip) + '" data-qp="' + esc(s.query_port || "") + '" data-gp="' + esc(s.game_port) + '">更新测试</span>'
      : '<span class="' + pingClass(pingShow) + '" title="服务端采集延迟">' + pingText + '</span><span class="test" data-ip="' + esc(s.ip) + '" data-qp="' + esc(s.query_port || "") + '" data-gp="' + esc(s.game_port) + '">测试</span>';

    var queueBadge = (s.queue && Number(s.queue) > 0)
      ? ' <span class="q-badge" title="排队人数">+' + Number(s.queue) + '</span>' : '';
    var playersCell = s.online
      ? '<div><span class="p-bar"><span class="p-fill' + fullCls + '" style="width:' + pct + '%"></span></span><span class="p-count">' + s.players + ' / ' + s.max_players + queueBadge + "</span></div>" +
        (s.bots > 0 ? '<div class="srv-meta">机器人 ' + s.bots + "</div>" : "")
      : '<span class="dim">离线</span>';

    var html = '<tr class="srv-row ' + (s.online ? "" : "offline-row") + '" data-ip="' + esc(s.ip) + '" data-qp="' + esc(s.query_port || "") + '" data-gp="' + esc(s.game_port || "") + '" title="点击展开人数统计（再次点击收起）">';
    html += '<td><div class="srv-name">' + esc(s.name) + pw + "</div>" +
            '<div class="srv-meta">' + meta.join(" · ") + "</div></td>";
    html += '<td>' + esc(s.map) + "</td>";
    html += "<td>" + playersCell + "</td>";
    html += '<td class="ping">' + pingSrc + "</td>";
    var cc = s.country_code || "";
    var cname = s.country || (cc ? "" : countryOf(s.ip));
    var cflag = s.flag || (cc ? flagOf(cc) : "");
    html += "<td>" + esc(cflag + (cflag ? " " : "") + cname) + "</td>";
    html += '<td><div class="btn-row">' +
            '<a class="mini act-connect" href="steam://connect/' + esc(s.ip) + ':' + esc(s.game_port) + '">连接</a>' +
            '<button class="mini" data-copy="steam://connect/' + esc(s.ip) + ':' + esc(s.game_port) + '">复制直连</button>' +
            '<button class="mini act-stats">统计</button>' +
            (s.ip === '202.189.22.132' && s.game_port === 7780 ? '<button class="mini act-roster" title="查看该服务器的在服玩家名单（来自服主公开数据）">👥 名单</button>' : '') +
            '<button class="mini follow-btn" data-follow-ip="' + esc(s.ip) + '" data-follow-gp="' + esc(s.game_port) + '" data-follow-online="' + (s.online ? "1" : "0") + '">跟随</button>' +
            "</div></td></tr>";

    if (s.player_list && (s.player_names || []).length > 0) {
      html += '<tr class="expand" id="' + upId + '" data-sub="' + upId + '"><td colspan="6">';
      html += '<div class="pl-title">当前玩家：' + s.player_names.length + ' 人</div><div class="pl-list">';
      s.player_names.forEach(function (n) {
        html += '<span class="pl-item">' + esc(n) + "</span>";
      });
      html += "</div>";
      html += "</td></tr>";
    }

    tbs.insertAdjacentHTML("beforeend", html);
  }


  var rosterCache = null, rosterKey = "";
  function openRoster(s) {
    var dlg = document.getElementById("rosterDlg");
    if (!dlg) return;
    var title = document.getElementById("rdTitle");
    var sub = document.getElementById("rdSub");
    var msg = document.getElementById("rdMsg");
    var list = document.getElementById("rdList");
    title.textContent = "在服名单";
    sub.textContent = (s.name || s.ip) + " · 加载中…";
    msg.textContent = "";
    msg.className = "rd-msg";
    list.innerHTML = "";
    dlg.showModal();
    var q = "?ip=" + encodeURIComponent(s.ip);
    if (s.game_port) q += "&gp=" + encodeURIComponent(s.game_port);
    fetch(ROSTER_API + q, { cache: "no-store" })
      .then(function (r) {
        if (!r.ok) {
          if (r.status === 404) throw new Error("该服务器不支持名单查询");
          if (r.status === 502) throw new Error("名单数据已过期，请稍后再试");
          if (r.status === 503) throw new Error("采集服务尚未就绪");
          throw new Error("名单获取失败 (HTTP " + r.status + ")");
        }
        return r.json();
      })
      .then(function (d) {
        var list2 = document.getElementById("rdList");
        var msg2 = document.getElementById("rdMsg");
        var sub2 = document.getElementById("rdSub");
        var players = d.players || [];
        var n = players.length;
        var pc = (d.playerCount != null) ? d.playerCount : n;
        sub2.textContent = (pc != null ? pc : n) + " 人在服" +
          (d.connectingCount ? " · " + d.connectingCount + " 正在加入" : "") +
          (d.ageSeconds != null ? " · 官网数据 Age " + Math.round(d.ageSeconds) + "s" : "") +
          (d.collectedAt ? " · 本机采集于 " + new Date(d.collectedAt).toLocaleTimeString() : "");
        // 固定校验行容器(不再每次新增元素)
        var vBox = document.getElementById("rdVerify");
        if (vBox) {
          var vf = d.verify || {};
          if (vf.available) {
            var a2s = vf.a2sPlayers;
            var match = (Number(a2s) === Number(pc));
            vBox.className = "rd-verify " + (match ? "ok" : "bad");
            vBox.innerHTML = (match ? '✓ 人数校验一致' : '⚠ 人数不匹配') +
              ' · 官网名单 ' + pc + ' 人 / 浏览器 ' + a2s + ' 人' +
              (vf.a2sMaxPlayers != null ? '（上限 ' + vf.a2sMaxPlayers + '）' : '');
            vBox.hidden = false;
            if (!match) {
              msg2.textContent = "官网名单人数与服务端浏览器人数不一致，名单可能有误，仅供参考。";
              msg2.className = "rd-msg err";
            }
          } else {
            vBox.className = "rd-verify off";
            vBox.innerHTML = "．浏览器人数不可用，暂无校验";
            vBox.hidden = false;
          }
        }
        if (n === 0) {
          msg2.textContent = "暂无名单数据";
          return;
        }
        var html = '<div class="rd-grid">';
        players.forEach(function (p, i) {
          html += '<div class="rd-item"><span class="rd-idx">' + (i + 1) + "</span><span>" + esc(p.name || "(未知)") + "</span></div>";
        });
        html += "</div>";
        list2.innerHTML = html;
      })
      .catch(function (e) {
        var msg3 = document.getElementById("rdMsg");
        var sub3 = document.getElementById("rdSub");
        msg3.textContent = e.message || "获取失败";
        msg3.className = "rd-msg err";
        sub3.textContent = (s.name || s.ip);
      });
  }

  var dlgClose = null;
  if (!dlgClose) {
    dlgClose = function () {
      var d = document.getElementById("rosterDlg");
      if (d) d.close();
    };
    var rc = document.getElementById("rdClose");
    if (rc) rc.addEventListener("click", dlgClose);
    var rd = document.getElementById("rosterDlg");
    if (rd) rd.addEventListener("click", function (ev) { if (ev.target === rd) rd.close(); });
  }


  function countryOf(ip) {
    if (!ip) return "未知";
    var o1 = parseInt(ip.split(".")[0], 10);
    if (ip.indexOf("10.") === 0 || ip.indexOf("192.168.") === 0 || ip.indexOf("172.") === 0) return "内网";
    if (o1 === 202 || o1 === 203) return "亚太";
    if (o1 === 5 || o1 === 37 || o1 === 45 || o1 === 46 || o1 === 51 || o1 === 62 || o1 === 78 || o1 === 79 || o1 === 88 || o1 === 91 || o1 === 92 || o1 === 93 || o1 === 94 || o1 === 95 || o1 === 109 || o1 === 145 || o1 === 149 || o1 === 151 || o1 === 159 || o1 === 168 || o1 === 176 || o1 === 178 || o1 === 185 || o1 === 188 || o1 === 194 || o1 === 195 || o1 === 208 || o1 === 213) return "欧洲";
    if (o1 === 66 || o1 === 67 || o1 === 68 || o1 === 69 || o1 === 70 || o1 === 72 || o1 === 74 || o1 === 104 || o1 === 108 || o1 === 142 || o1 === 162 || o1 === 173 || o1 === 198) return "北美";
    return "其他";
  }

  // ISO-2 国家代码 -> 国旗 emoji（无码回退空串）
  function flagOf(code) {
    if (!code || code.length !== 2) return "";
    var u = code.toUpperCase();
    var a = u.charCodeAt(0), b = u.charCodeAt(1);
    if (a < 65 || a > 90 || b < 65 || b > 90) return "";
    return String.fromCodePoint(0x1F1E6 + a - 65) + String.fromCodePoint(0x1F1E6 + b - 65);
  }

  // ============ WebSocket ============
  var ws = null, wsTimer = null, pendingPing = null;

  function ensureWs() {
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    try {
      ws = new WebSocket(WS_URL);
    } catch (e) {
      ws = null; return;
    }
    ws.onopen = function () {
      if (pendingPing) {
        ws.send(JSON.stringify(pendingPing));
        pendingPing = null;
      }
    };
    ws.onmessage = function (ev) {
      var m;
      try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.type === "pong") {
        $$(".ping .testing").forEach(function (x) {
          if (x.dataset.ip === m.ip &&
              String(x.dataset.gp || "") === String(m.game_port || "")) {
            x.classList.remove("testing");
          }
        });
        if (!m.ok || m.rtt_ms == null) {
          var t2 = $$(".ping .test").find(function (x) {
            return x.dataset.ip === m.ip &&
                   String(x.dataset.gp || "") === String(m.game_port || "");
          });
          if (t2) t2.textContent = "超时";
          return;
        }
        var key = m.ip + ":" + (m.game_port || "") + ":" + m.query_port;
        state.pingCache[key] = m.rtt_ms;
        buildRows();
      } else if (m.type === "added") {
        var box = document.getElementById("addMsg");
        if (box) {
          box.textContent = m.ok ? "已添加，约 30 秒后出现在列表。" : "添加失败：" + (m.error || "未知错误");
          box.className = m.ok ? "add-msg ok" : "add-msg";
        }
      }
    };
    ws.onclose = function () {
      ws = null;
      if (wsTimer) clearTimeout(wsTimer);
      wsTimer = setTimeout(ensureWs, 5000);
    };
    ws.onerror = function () {
      try { ws.close(); } catch (e) {}
    };
  }

  function sendPing(ip, qp, gp) {
    ensureWs();
    var payload = { type: "ping", ip: ip, query_port: qp || null, game_port: gp || null };
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    } else {
      pendingPing = payload;
    }
  }


  // ============ 统计图表 ============
  var chartDetail = {
    host: null, qp: null, gp: null, chart: null, mapSet: {},
    dps: [], rawDps: [], mapRuns: [], rawRtt: [], acc: [], rttAcc: [],
    visible: false,
    rttShown: false,
    playersShown: true,
    timespan: "b1h",
    renderedSpan: null, bandColors: null,
    supportedMaps: [],
    customRange: null,
  };

  // ---- 日志范围记忆（跨服务器、跨会话）----
  var SPAN_KEY = "s44-chart-span";
  function loadSpanMemo() {
    var v = null;
    try { v = localStorage.getItem(SPAN_KEY); } catch (e) {}
    if (v && v.charAt(0) === "{") {
      try {
        var p = JSON.parse(v);
        if (p && p.start && p.end && p.startTs && p.endTs) return p;
      } catch (e) {}
      return "b1h";
    }
    return (v === "b1h" || v === "b3h" || v === "b6h" || v === "b12h" || v === "b1d" || v === "b3d" || v === "b7d") ? v : "b1h";
  }
  function saveSpanMemo(v) {
    var val = (typeof v === "string") ? v : JSON.stringify(v);
    try { localStorage.setItem(SPAN_KEY, val); } catch (e) {}
  }

  // ============ 自定义日期范围（日历） ============
  var calPattern = /^\d{4}-\d{2}-\d{2}$/;
  // ---- 弹窗锚定工具：把 dialog 定位到触发按钮正下方（视口边缘自动回折） ----
  function anchorDlgTo(dlg, btn) {
    if (!dlg || !btn) return;
    dlg.style.position = "fixed";
    dlg.style.margin = "0";
    // 固定宽度避免 dialog 首次 showModal 时宽度未稳定
    if (!dlg.style.width) dlg.style.width = "min(480px, 92vw)";
    var place = function () {
      var br = btn.getBoundingClientRect();
      var dr = dlg.getBoundingClientRect();
      var dw = dr.width || 480;
      var dh = dr.height || 320;
      var vw = window.innerWidth || document.documentElement.clientWidth;
      var vh = window.innerHeight || document.documentElement.clientHeight;
      // 水平：优先左对齐按钮；溢出右缘则改为右对齐按钮右缘；极端情况贴边
      var left = Math.round(br.left);
      if (left + dw > vw - 8) left = Math.round(br.right - dw);
      if (left + dw > vw - 8) left = Math.round(vw - dw - 8);
      if (left < 8) left = 8;
      var top;
      if (br.bottom < 8) {
        // 按钮在视口上方不可见：贴视口顶部
        top = 8;
      } else if (br.top > vh - 8) {
        // 按钮在视口下方不可见：贴视口底部
        top = Math.round(vh - dh - 8);
      } else {
        top = Math.round(br.bottom + 6);
      }
      if (top + dh > vh - 8) {
        if (br.top - 6 - dh >= 8) {
          top = Math.round(br.top - 6 - dh);
        } else {
          top = Math.round(Math.max(8, vh - dh - 8));
        }
      }
      dlg.style.left = left + "px";
      dlg.style.top = top + "px";
    };
    place();
    // 再等一帧重排后修正一次（字号/插图加载导致的尺寸变化）
    if (window.requestAnimationFrame) requestAnimationFrame(function () { if (dlg.open) place(); });
  }
  window.anchorDlgTo = anchorDlgTo;  // 供联动模块 IIFE 使用
  function anchorDlg(dlg, ev) {
    // ev 是点击事件，取其目标按钮
    if (!dlg) return;
    var btn = ev && ev.target ? (ev.target.closest ? ev.target : null) : null;
    if (btn) anchorDlgTo(dlg, btn);
  }

  function calOpen(btn) {
    var dlg = document.getElementById("calDlg");
    if (!dlg) return;
    if (btn) dlg.dataset.anchorId = btn.id || "cpCal";
    var s = document.getElementById("calStart");
    var e = document.getElementById("calEnd");
    var now = new Date();
    var iso = [now.getFullYear(), ("0" + (now.getMonth() + 1)).slice(-2), ("0" + now.getDate()).slice(-2)].join("-");
    if (s) { s.value = iso; s.max = iso; }
    if (e) { e.value = iso; e.max = iso; }
    var msg = document.getElementById("calMsg");
    if (msg) { msg.textContent = ""; msg.className = "add-msg"; }
    if (dlg.showModal) dlg.showModal();
    anchorDlgTo(dlg, btn || document.getElementById("cpCal"));
  }
  function calClose() {
    var dlg = document.getElementById("calDlg");
    if (dlg && dlg.close) dlg.close();
  }
  function calApply() {
    var sEl = document.getElementById("calStart");
    var eEl = document.getElementById("calEnd");
    var msg = document.getElementById("calMsg");
    var err = function (t) { if (msg) { msg.textContent = t; msg.className = "add-msg cal-msg-err"; } return false; };
    var sVal = (sEl && sEl.value) || "";
    var eVal = (eEl && eEl.value) || "";
    if (!calPattern.test(sVal) || !calPattern.test(eVal)) return err("请选择有效的开始/结束日期");
    var sp = new Date(sVal + "T00:00:00").getTime() / 1000;
    var ep = new Date(eVal + "T00:00:00").getTime() / 1000 + 86400 - 1;
    if (sp > ep) return err("开始日期不能晚于结束日期");
    if (ep - sp >= 7 * 86400) return err("范围最长 7 天");
    var rangeText = sVal + " ~ " + eVal;
    chartDetail.timespan = "custom";
    chartDetail.customRange = { start: sVal, end: eVal, startTs: Math.floor(sp), endTs: Math.floor(ep), label: rangeText };
    saveSpanMemo(chartDetail.customRange);
    var srv = state.servers.find(function (x) { return srvMatchKey(x, chartDetail.host, chartDetail.qp, chartDetail.gp); });
    if (srv) fetchStats(srv, "custom");
    return true;
  }

  var MAX_RENDER_POINTS = 2000;   // 渲染时均匀抽稀上限（数据全量保留）

  function hexToRgba(hex, a) {
    var h = hex.replace("#", "");
    if (h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var n = parseInt(h, 16);
    return "rgba(" + ((n >> 16) & 255) + "," + ((n >> 8) & 255) + "," + (n & 255) + "," + a + ")";
  }

  var mapBandPlugin = {
    id: "mapBands",
    beforeDatasetsDraw: function (chart) {
      var xa = chart.scales && chart.scales.x;
      var ya = chart.scales && chart.scales.y;
      if (!xa || !ya || !chartDetail.mapRuns || !chartDetail.mapRuns.length) return;
      var ctx2 = chart.ctx;
      var colors = chartDetail.bandColors || (chartDetail.bandColors = {});
      chartDetail.mapRuns.forEach(function (m) {
        if (m.end <= m.start) return;
        var name = m.name || "未知地图";
        if (!colors[name]) colors[name] = ctxPalette[Object.keys(colors).length % ctxPalette.length];
        var x0 = xa.getPixelForValue(m.start * 1000);
        var x1 = xa.getPixelForValue(m.end * 1000);
        if (isNaN(x0) || isNaN(x1)) return;
        var yTop = ya.top;
        var yBot = ya.getPixelForValue(0);
        ctx2.save();
        ctx2.fillStyle = hexToRgba(colors[name], 0.12);
        ctx2.fillRect(x0, yTop, Math.max(1, x1 - x0), yBot - yTop);
        if (x1 - x0 > 70) {
          ctx2.fillStyle = colors[name];
          ctx2.globalAlpha = 0.95;
          ctx2.font = '11px "Segoe UI","Microsoft YaHei",sans-serif';
          ctx2.fillText(name, x0 + 5, yTop + 12);
        }
        ctx2.restore();
      });
    }
  };

  var PANEL_HTML =
    '<div id="panelWrap">' +
      '<div class="panel-head">' +
        '<div class="panel-title" id="chartTitle">服务器统计</div>' +
        '<div class="panel-ctrl">' +
          '<label class="chk">日志范围 <select id="cpSpan">' +
            '<option value="b1h" selected>最近 1 小时</option>' +
            '<option value="b3h">最近 3 小时</option>' +
            '<option value="b6h">最近 6 小时</option>' +
            '<option value="b12h">最近 12 小时</option>' +
            '<option value="b1d">最近 24 小时</option>' +
            '<option value="b3d">最近 3 天</option>' +
            '<option value="b7d">最近 7 天</option>' +
            '<option value="custom">自定义时间段</option>' +
          '</select></label>' +
          '<button type="button" id="cpCal" class="mini" title="选择自定义日期范围（最长 7 天）">📅</button>' +
          '<label class="chk"><input type="checkbox" id="cpPlayers" checked> 人数</label>' +
          '<label class="chk"><input type="checkbox" id="cpRtt"> 延迟</label>' +
          '<button type="button" id="chartExportPng" class="mini" title="导出高清图片">⬇ 图</button>' +
        '<button type="button" id="chartExportCsv" class="mini" title="导出数据表格">⬇ 表</button>' +
        '<button type="button" id="chartClose" class="mini">关闭</button>' +
        '</div>' +
      '</div>' +
      '<div class="chart-msg" id="chartErr"></div>' +
      '<div class="panel-body">' +
        '<div class="chart-box">' +
          '<div class="chart-wrap"><canvas id="chartCanvas"></canvas></div>' +
        '</div>' +
        '<div class="map-log"><div class="maplog-title">地图切换记录</div><div id="mapLog"></div></div>' +
      '</div>' +
    '</div>';

  function gE(id, stub) {
    var el = document.getElementById(id);
    return el || stub;
  }

  function chartErr() {
    return gE("chartErr", { textContent: "", className: "" });
  }

  // ---- 渲染抽稀：保留首末点 + 均匀步长抽样 ----
  function thinOut(arr, maxPts) {
    if (!arr || arr.length <= maxPts) return arr.slice();
    var step = (arr.length - 1) / (maxPts - 1);
    var out = [];
    for (var i = 0; i < maxPts; i++) {
      out.push(arr[Math.round(i * step)]);
    }
    return out;
  }

  function floorMin(ms) { return Math.floor(ms / 60000) * 60000; }
  function ceilMin(ms) { return Math.ceil(ms / 60000) * 60000; }

  function chartTimeSpan(pts) {
    return { t0: pts[0].x * 1000, t1: pts[pts.length - 1].x * 1000 };
  }

  // ---- 获取当前生效的窗口（默认全览）----
  // ---- 全览视图：始终显示全部数据范围 ----
  function currentView(pts) {
    if (!pts || !pts.length) return null;
    var sp = chartTimeSpan(pts);
    return { lo: sp.t0, hi: sp.t1 };
  }
  // ---- 在指定源数组上应用窗口、抽稀，并生成数据点（供人数/延迟共用）----
  function buildRenderSeries(src, cur) {
    var a = src.filter(function (p) { return p && p.x != null && p.x * 1000 >= cur.lo - 60000 && p.x * 1000 <= cur.hi + 60000; });
    if (!a.length) return { pts: [], series: [] };
    a = thinOut(a, MAX_RENDER_POINTS);
    return {
      pts: a,
      series: a.map(function (p) { return { x: p.x * 1000, y: p.y }; })
    };
  }

  function ensurePanel(ip, qp, gp) {
    var existing = document.getElementById("panelWrap");
    if (existing) {
      if (existing.dataset.ip === ip && String(existing.dataset.qp) === String(qp) &&
          String(existing.dataset.gp || "") === String(gp || "")) return existing;
      var oldHost = existing.closest("tr");
      if (oldHost) oldHost.remove();
    }
    var host = document.createElement("tr");
    host.id = "panelRow";
    host.innerHTML = '<td colspan="6" class="panel-cell"></td>';
    var cell = host.firstElementChild;
    cell.innerHTML = PANEL_HTML;
    var wrap = cell.querySelector("#panelWrap");
    wrap.dataset.ip = ip; wrap.dataset.qp = qp; wrap.dataset.gp = gp || "";
    var rowEl = findRowEl(ip, qp, gp);
    if (rowEl) {
      var nxt = rowEl.nextElementSibling;
      if (nxt && nxt.classList && nxt.classList.contains("expand") &&
          nxt.dataset && nxt.dataset.sub) {
        rowEl = nxt;
      }
      rowEl.insertAdjacentElement("afterend", host);
    } else {
      tbs.appendChild(host);
    }
    return wrap;
  }

  function removePanel() {
    var existing = document.getElementById("panelWrap");
    if (existing) {
      var host = existing.closest("tr");
      if (host) host.remove();
    }
  }

  function reapplyPanel() {
    if (!chartDetail.visible || !chartDetail.host) return;
    var s = state.servers.find(function (x) {
      return srvMatchKey(x, chartDetail.host, chartDetail.qp, chartDetail.gp);
    });
    if (!s) { collapseStats(); return; }
    var wrap = document.getElementById("panelWrap");
    if (!wrap) {
      var w2 = ensurePanel(chartDetail.host, chartDetail.qp, chartDetail.gp);
      loadPanelState(w2);
      chartDetail.chart = null;
      fetchStats(s, chartDetail.timespan);
      return;
    }
    var rowEl = findRowEl(chartDetail.host, chartDetail.qp, chartDetail.gp);
    var host = wrap.closest("tr");
    if (rowEl && host) {
      var nxt = rowEl.nextElementSibling;
      if (nxt && nxt.classList && nxt.classList.contains("expand") &&
          nxt.dataset && nxt.dataset.sub) {
        rowEl = nxt;
      }
      if (rowEl !== host && rowEl.nextElementSibling !== host) {
        rowEl.insertAdjacentElement("afterend", host);
      }
      var tEl = host.querySelector("#chartTitle");
      if (tEl) {
        if (s) tEl.textContent = s.name + " · 人数统计";
      }
    }
  }

  function loadPanelState(wrap) {
    var spanEl = wrap.querySelector("#cpSpan");
    if (spanEl) {
      if (chartDetail.timespan === "custom" && chartDetail.customRange) {
        var optC = spanEl.querySelector("option[value=custom]");
        if (optC) optC.textContent = "自定义：" + (chartDetail.customRange.label || "").slice(5);
        spanEl.value = "custom";
      } else {
        spanEl.value = chartDetail.timespan || "b1h";
      }
    }
    var playersEl = wrap.querySelector("#cpPlayers");
    if (playersEl) playersEl.checked = chartDetail.playersShown !== false;
    var rttEl = wrap.querySelector("#cpRtt");
    if (rttEl) rttEl.checked = chartDetail.rttShown === true;
  }

  function openStats(s) {
    var ip = s.ip, qp = s.query_port, gp = s.game_port;
    var same = chartDetail.host === ip && chartDetail.qp === qp &&
               String(chartDetail.gp || "") === String(gp || "");
    if (same && chartDetail.visible) {
      collapseStats();
      return;
    }
    chartDetail.host = ip; chartDetail.qp = qp; chartDetail.gp = gp;
    if (chartDetail.chart) {
      try { chartDetail.chart.destroy(); } catch (e) {}
      chartDetail.chart = null;
    }
    chartDetail.bandColors = null;
    chartDetail.renderedSpan = null;
    chartDetail.playersShown = true;
    chartDetail.rttShown = false;
    chartDetail.dps = []; chartDetail.rawDps = [];
    chartDetail.rawRtt = []; chartDetail.mapRuns = [];
    chartDetail.acc = []; chartDetail.rttAcc = [];
    var memo = loadSpanMemo();
    if (typeof memo === "string") {
      chartDetail.timespan = memo;
      chartDetail.customRange = null;
    } else {
      chartDetail.timespan = "custom";
      chartDetail.customRange = memo;
    }
    $$(".srv-row").forEach(function (r) { r.classList.remove("row-active"); });
    var wrap = ensurePanel(ip, qp, gp);
    loadPanelState(wrap);
    var rowEl = findRowEl(ip, qp, gp);
    if (rowEl && rowEl !== document.getElementById("panelRow"))
      rowEl.classList.add("row-active");
    if (s) wrap.querySelector("#chartTitle").textContent = s.name + " · 人数统计";
    wrap.scrollIntoView({ behavior: "smooth", block: "nearest" });
    chartDetail.visible = true;
    fetchStats(s);
  }

  function collapseStats() {
    removePanel();
    $$(".srv-row").forEach(function (r) { r.classList.remove("row-active"); });
    if (chartDetail.chart) {
      chartDetail.chart.destroy();
      chartDetail.chart = null;
    }
    chartDetail.host = null;
    chartDetail.visible = false;
  }

  function srvMatchKey(x, ip, qp, gp) {
    if (x.ip !== ip || String(x.query_port || "") !== String(qp || "")) return false;
    if (gp != null && x.game_port != null && String(x.game_port) !== String(gp)) return false;
    return true;
  }

  function findRowEl(ip, qp, gp) {
    var rows = $$(".srv-row");
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset.ip === ip && String(rows[i].dataset.qp || "") === String(qp || "")) {
        if (gp == null || String(rows[i].dataset.gp || "") === String(gp || "")) return rows[i];
      }
    }
    return null;
  }

  function fetchStats(s, span) {
    var ip = s.ip, qp = s.query_port;
    var isCustom = (span === "custom") || (!span && chartDetail.timespan === "custom");
    var spanKey = span || chartDetail.timespan || loadSpanMemo();
    if (typeof spanKey !== "string") spanKey = "b7d";
    if (isCustom) spanKey = "b7d";
    if (!ip || !qp) {
      chartErr().textContent = "该服务器缺少查询端口信息，无法拉取图表！";
      return;
    }
    var displaySpan = isCustom ? "custom" : spanKey;
    chartDetail.timespan = displaySpan;
    var spanEl = document.getElementById("cpSpan");
    if (spanEl) {
      spanEl.value = displaySpan;
      if (isCustom && chartDetail.customRange) {
        var optC2 = spanEl.querySelector("option[value=custom]");
        if (optC2) optC2.textContent = "自定义：" + (chartDetail.customRange.label || "").slice(5);
      }
    }
    chartErr().textContent = "加载中…";
    var statsUrl = STATS_API + "?ip=" + encodeURIComponent(ip) + "&timespan=" + spanKey;
    if (s.game_port != null && s.game_port !== "") statsUrl += "&gp=" + encodeURIComponent(s.game_port);
    fetch(statsUrl, { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (chartDetail.host !== ip ||
            String(chartDetail.qp || "") !== String(qp || "") ||
            String(chartDetail.gp || "") !== String(s.game_port || "")) return;
        if (!d || !d.ok) {
          chartErr().textContent = (d && d.error) || "接口返回值异常";
          return;
        }
        var series = d.series || [];
        var cr = chartDetail.customRange;
        var cpStart = (cr && cr.startTs) ? cr.startTs : null;
        var cpEnd = (cr && cr.endTs) ? cr.endTs : null;
        var rawCount = (series.find(function (s2) { return s2.name === "count"; }) || {}).points || [];
        var rawRttPts = (series.find(function (s2) { return s2.name === "rtt"; }) || {}).points || [];
        var rawMaps = (series.find(function (s2) { return s2.name === "map_runs"; }) || {}).events || [];
        if (cr && cpStart && cpEnd) {
          rawCount = rawCount.filter(function (p) { return p.x >= cpStart && p.x <= cpEnd; });
          rawRttPts = rawRttPts.filter(function (p) { return p.x >= cpStart && p.x <= cpEnd; });
          rawMaps = rawMaps.map(function (m) {
            if (m.end < cpStart || m.start > cpEnd) return null;
            return { name: m.name, start: Math.max(m.start, cpStart), end: Math.min(m.end, cpEnd) };
          }).filter(function (m) { return m && m.end > m.start; });
        }
        chartDetail.dps = rawCount;
        chartDetail.rawRtt = rawRttPts;
        chartDetail.mapRuns = rawMaps;
        chartDetail.rawDps = stripNulls(chartDetail.dps);
        chartDetail.rawRtt = stripNulls(chartDetail.rawRtt);
        chartDetail.supportedMaps = (chartDetail.mapRuns || []).map(function (m) { return m.name; });
        renderChart(ip);
        renderMapLog();
        var npts = (chartDetail.rawDps || []).length;
        var nmaps = (chartDetail.mapRuns || []).length;
        var srv = state.servers.find(function (x) { return srvMatchKey(x, ip, qp, s.game_port); });
        if (srv) gE("chartTitle", {}).textContent = srv.name + " · 人数统计";
        var info = "已加载 " + npts + " 个采样点（" + chartDetail.timespan + "）";
        if (nmaps > 0) info += " · " + nmaps + " 段地图";
        chartErr().textContent = (npts > 0 ? info : "暂无历史数据，采集器开始记录后约 1 分钟可见");
        chartErr().className = npts > 0 ? "chart-msg ok" : "chart-msg";
      })
      .catch(function (e) {
        chartErr().textContent = "统计加载失败：" + e.message;
      });
  }

  function stripNulls(arr) {
    return (arr || []).filter(function (p) { return p && p.x != null; });
  }

  function renderMapLog() {
    var box = document.getElementById("mapLog");
    if (!box) return;
    var runs = (chartDetail.mapRuns || []).slice().sort(function (a, b) { return b.end - a.end; });
    if (!runs.length) {
      box.innerHTML = '<div class="dim">当前时间内暂无地图切换记录</div>';
      return;
    }
    var colors = chartDetail.bandColors || (chartDetail.bandColors = {});
    var minT = Infinity, maxT = -Infinity;
    chartDetail.acc.forEach(function (p) { if (p.x < minT) minT = p.x; if (p.x > maxT) maxT = p.x; });
    var total = (maxT - minT) || 1;
    var html = "";
    runs.forEach(function (m) {
      if (m.end <= m.start) return;
      var name = m.name || "未知地图";
      if (!colors[name]) colors[name] = ctxPalette[Object.keys(colors).length % ctxPalette.length];
      var dur = Math.max(1, m.end - m.start);
      var pct = Math.min(100, Math.round(dur * 100 / total));
      html += '<div class="maplog-item">' +
              '<span class="ml-time">' + fmtShort(m.start) + "</span>" +
              '<span class="ml-track"><span class="ml-fill" style="width:' + pct + '%;background:' + esc(colors[name]) + '"></span></span>' +
              '<span class="ml-name" title="' + esc(name) + '">' + esc(name) + "</span>" +
              '<span class="ml-dur">' + fmtDur(dur) + "</span></div>";
    });
    box.innerHTML = html;
  }

  function fmtShort(x) {
    var d = new Date(x * 1000);
    function p(n) { return (n < 10 ? "0" : "") + n; }
    return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }

  function fmtDur(sec) {
    if (sec < 60) return sec + "s";
    if (sec < 3600) return Math.round(sec / 60) + "m";
    if (sec < 86400) return (sec / 3600).toFixed(1).replace(/\.0$/, "") + "h";
    return (sec / 86400).toFixed(1).replace(/\.0$/, "") + "d";
  }

  function fmtFromTo(x0, x1) {
    function f(x) {
      var d = new Date(x * 1000);
      function p(n) { return (n < 10 ? "0" : "") + n; }
      return p(d.getMonth() + 1) + "-" + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
    }
    return f(x0) + " ~ " + f(x1);
  }

  function renderChart(ip) {
    if (chartDetail.host !== ip) return;
    var ctx = document.getElementById("chartCanvas");
    if (!ctx) return;
    var wrap = document.getElementById("panelWrap");
    if (!wrap || wrap.hidden) return;
    var cur = currentView(chartDetail.rawDps);
    var count = buildRenderSeries(chartDetail.rawDps, cur);
    var rtts = null;
    if (chartDetail.rawRtt && chartDetail.rawRtt.length) {
      rtts = buildRenderSeries(chartDetail.rawRtt, cur);
    }
    chartDetail.acc = count.pts;
    chartDetail.rttAcc = rtts ? rtts.pts : [];
    var pcSelected = (document.getElementById("cpPlayers") || { checked: true }).checked;
    var rttSelected = (document.getElementById("cpRtt") || { checked: false }).checked;
    var datasets = [];
    if (pcSelected && count.series.length) {
      datasets.push({
        label: "人数",
        data: count.series,
        borderColor: "#67c23a",
        backgroundColor: "rgba(103,194,58,0.12)",
        fill: true,
        tension: 0.25,
        pointRadius: 0,
        borderWidth: 2
      });
    }
    if (rttSelected && rtts && rtts.series.length) {
      datasets.push({
        label: "延迟 (ms)",
        data: rtts.series,
        borderColor: "#409eff",
        backgroundColor: "rgba(64,158,255,0.06)",
        fill: false,
        tension: 0.25,
        pointRadius: 0,
        borderWidth: 1.5,
        yAxisID: "yR"
      });
    }
    var showRttAxis = rttSelected && rtts && rtts.series.length;
    var scalesObj = {
      x: {
        type: "time",
        min: cur.lo,
        max: cur.hi,
        time: {
          tooltipFormat: "MM-dd HH:mm",
          displayFormats: { minute: "HH:mm", hour: "MM-dd HH:00", day: "MM-dd" }
        }
      },
      y: { beginAtZero: true, ticks: { precision: 0 }, title: { display: true, text: "人数" } }
    };
    if (showRttAxis) {
      scalesObj.yR = {
        position: "right",
        beginAtZero: true,
        grid: { drawOnChartArea: false },
        title: { display: true, text: "延迟 (ms)" }
      };
    }
    var opts = {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      interaction: { mode: "index", intersect: false },
      parsing: false,
      normalized: true,
      plugins: {
        legend: {
          display: (pcSelected && count.series.length) || (rttSelected && rtts && rtts.series.length),
          labels: { color: "#7f8b99" }
        },
        tooltip: {
          mode: "index",
          intersect: false,
          callbacks: {
            afterBody: function (items) {
              if (!items || !items.length) return "";
              var xs = items[0].parsed.x / 1000;
              var runs = chartDetail.mapRuns || [];
              for (var k = 0; k < runs.length; k++) {
                if (xs >= runs[k].start && xs <= runs[k].end) {
                  return "地图: " + runs[k].name;
                }
              }
              return "";
            }
          }
        },
      },
      scales: scalesObj,
    };
    if (!chartDetail.chart) {
      chartDetail.chart = new Chart(ctx, {
        type: "line",
        data: { datasets: datasets },
        options: opts,
        plugins: [mapBandPlugin]
      });
    } else {
      chartDetail.chart.data.datasets = datasets;
      chartDetail.chart.options = opts;
      if (chartDetail.chart.config && chartDetail.chart.config.plugins) {
        if (chartDetail.chart.config.plugins.indexOf(mapBandPlugin) < 0) {
          chartDetail.chart.config.plugins.push(mapBandPlugin);
        }
      }
    }
    if (chartDetail.chart.update) chartDetail.chart.update("none");
    if (window.requestAnimationFrame) {
      requestAnimationFrame(function () { if (chartDetail.chart) chartDetail.chart.resize(); });
    }
  }

  // ============ 事件 ============
  function handleCopy(text, cb) {
    var done = function (ok) { if (cb) cb(ok); };
    if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(function () { done(true); }, function () {
        done(fallbackCopy(text));
      });
    } else {
      done(fallbackCopy(text));
    }
  }

  function fallbackCopy(text) {
    var ok = false;
    try {
      var ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      ok = document.execCommand("copy");
      document.body.removeChild(ta);
    } catch (e) { ok = false; }
    return ok;
  }

  function findRow(el) {
    while (el && el !== tbs) {
      if (el.tagName && el.tagName.toLowerCase() === "tr" && el.dataset && el.dataset.ip) return el;
      el = el.parentNode;
    }
    return null;
  }

    tbs.addEventListener("click", function (ev) {
    var t = ev.target;
    if (t.tagName === "A") return;
    if (t.classList && t.classList.contains("test")) {
      t.textContent = "测试中…";
      t.classList.add("testing");
      sendPing(t.dataset.ip, t.dataset.qp, t.dataset.gp);
    } else if (t.classList && t.classList.contains("act-stats")) {
      var row = findRow(t);
      if (row) {
        var s = state.servers.find(function (x) { return srvMatchKey(x, row.dataset.ip, row.dataset.qp, row.dataset.gp); });
        if (s) openStats(s);
      }
    } else if (t.classList && t.classList.contains("act-roster")) {
      var grow = findRow(t);
      if (grow) {
        var gs = state.servers.find(function (x) { return srvMatchKey(x, grow.dataset.ip, grow.dataset.qp, grow.dataset.gp); });
        if (gs) { ev.stopPropagation(); openRoster(gs); }
      }
    } else if (t.classList && t.classList.contains("follow-btn")) {
      ev.stopPropagation();
      window.followFns && window.followFns.set(
        t.getAttribute("data-follow-ip"),
        t.getAttribute("data-follow-gp"),
        t.getAttribute("data-follow-online") === "1"
      );
      return;
    } else if (t.dataset && t.dataset.copy) {
      var btn = t;
      handleCopy(btn.dataset.copy, function (ok) {
        if (btn.classList.contains("mini")) {
          var old = btn.textContent;
          btn.textContent = ok ? "已复制" : "复制失败";
          setTimeout(function () { btn.textContent = old; }, 1200);
        }
      });
    } else {
      var row = findRow(t);
      if (row && !t.closest(".btn-row") && !t.closest(".ping")) {
        var s2 = state.servers.find(function (x) { return srvMatchKey(x, row.dataset.ip, row.dataset.qp, row.dataset.gp); });
        if (s2) openStats(s2);
      }
    }
  });

  $$("th.c-sort").forEach(function (th) {
    th.addEventListener("click", function () {
      var key = th.dataset.key;
      if (state.sortKey === key) state.sortAsc = !state.sortAsc;
      else { state.sortKey = key; state.sortAsc = (key === "name" || key === "map"); }
      refreshSortArrows();
      savePrefs();
      buildRows();
    });
  });

  ["fltNonEmpty", "fltFull", "fltPw", "fltOnline", "q"].forEach(function (id) {
    var el = document.getElementById(id);
    el.addEventListener(el.tagName === "INPUT" && el.type === "search" ? "input" : "change", function () {
      savePrefs();
      buildRows();
    });
  });

  var dlg = document.getElementById("addDlg");
  $("#btnAdd").addEventListener("click", function () { dlg.showModal(); });
  $("#addCancel").addEventListener("click", function () { dlg.close(); });
  $("#addForm").addEventListener("submit", function (ev) {
    ev.preventDefault();
    ensureWs();
    var payload = { type: "add", ip: $("#addIp").value.trim(), port: $("#addPort").value.trim() };
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(payload));
    else pendingPing = payload;
  });

    setInterval(function () {
    if (chartDetail.visible && chartDetail.host) {
      var s4 = state.servers.find(function (x) { return srvMatchKey(x, chartDetail.host, chartDetail.qp, chartDetail.gp); });
      if (s4) fetchStats(s4, chartDetail.timespan);
    }
    if (state.totalVisible) fetchTotal(state.totalSpan);
  }, 30000);
    window.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && chartDetail.visible) {
      collapseStats();
    }
  });

  // ============ 导出图表 (后端PNG高清 + CSV) ============
  function getTheme() {
    try {
      var t = localStorage.getItem("s44-theme") || "auto";
      if (t === "dark") return "dark";
      if (t === "light") return "light";
      var dark = (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches);
      return dark ? "dark" : "light";
    } catch (e) { return "dark"; }
  }

  function exportChartPng(kind) {
    var ip = "", gp = "", span = "";
    if (kind === "total") {
      ip = "total";
      span = state.totalSpan || "b1h";
    } else {
      if (!chartDetail.host) { alert("请先打开某台服务器的统计"); return; }
      ip = chartDetail.host;
      gp = chartDetail.gp || "";
      span = chartDetail.timespan || "b1d";
      if (span === "custom") span = "b7d";
    }
    var theme = getTheme();
    var url = STATS_API.replace("/stats", "/chart-image") + "?ip=" + encodeURIComponent(ip)
      + (gp ? ("&gp=" + encodeURIComponent(gp)) : "")
      + "&timespan=" + encodeURIComponent(span)
      + "&scale=2&theme=" + theme;
    // 下载
    var a = document.createElement("a");
    a.href = url;
    a.download = (kind === "total" ? "s44-total-" : "s44-server-") + span + "-" + theme + ".png";
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { a.remove(); }, 500);
  }

  function exportChartCsv(kind) {
    var ip = "", gp = "", span = "";
    if (kind === "total") {
      // 全服CSV暂不支持后端直接导出, 回落地到原始逻辑(仅两列)
      alert("全服导出暂仅支持图片, 单台服务器支持数据表格");
      return;
    } else {
      if (!chartDetail.host) { alert("请先打开某台服务器的统计"); return; }
      ip = chartDetail.host;
      gp = chartDetail.gp || "";
      span = chartDetail.timespan || "b1d";
      if (span === "custom") span = "b7d";
    }
    var url = STATS_API.replace("/stats", "/stats-csv") + "?ip=" + encodeURIComponent(ip)
      + "&gp=" + encodeURIComponent(gp) + "&timespan=" + encodeURIComponent(span);
    var a = document.createElement("a");
    a.href = url;
    a.download = "s44-server-" + span + ".csv";
    document.body.appendChild(a);
    a.click();
    setTimeout(function () { a.remove(); }, 500);
  }


      document.addEventListener("click", function (ev) {
    var t = ev.target;
    if (t && t.id === "chartClose") {
      collapseStats();
    }
    if (t && t.id === "chartExportPng") {
      exportChartPng("single");
      return;
    }
    if (t && t.id === "chartExportCsv") {
      exportChartCsv("single");
      return;
    }
    if (t && t.id === "tcExportPng") {
      exportChartPng("total");
      return;
    }
    if (t && t.id === "tcExportCsv") {
      exportChartCsv("total");
      return;
    }
    if (t && t.id === "tcClose") {
      toggleTotalCard(false);
    } else if (state.totalVisible) {
      var card = document.getElementById("totalCard");
      var pill2 = document.getElementById("totalPill");
      if (card && !card.hidden && !(card.contains(t)) && !(pill2 && pill2.contains(t))) {
        toggleTotalCard(false);
      }
    }
  });
  var totalPill = document.getElementById("totalPill");
  if (totalPill) totalPill.addEventListener("click", function (ev) {
    ev.stopPropagation();
    toggleTotalCard();
  });

    document.addEventListener("change", function (ev) {
    var t = ev.target;
    if (t && t.id === "tcSpan") { fetchTotal(t.value); return; }
    if (!t || !chartDetail.visible || !chartDetail.host) return;
    var wrap = t.closest ? t.closest("#panelWrap") : null;
    if (!wrap) return;
    if (t.id === "cpPlayers") {
      chartDetail.playersShown = t.checked;
      if (chartDetail.chart) renderChart(chartDetail.host);
    } else if (t.id === "cpRtt") {
      chartDetail.rttShown = t.checked;
      if (chartDetail.chart) renderChart(chartDetail.host);
    } else if (t.id === "cpSpan") {
      if (t.value === "custom") { calOpen(); return; }
      chartDetail.timespan = t.value;
      chartDetail.customRange = null;
      saveSpanMemo(t.value);
      var s5 = state.servers.find(function (x) { return srvMatchKey(x, chartDetail.host, chartDetail.qp, chartDetail.gp); });
      if (s5) fetchStats(s5, t.value);
    }
  });
  // ============ 全服在线总人数 ============
  function updateTotalPill() {
    var tp = 0;
    state.servers.forEach(function (s) { if (s.online) tp += (Number(s.players) || 0) + (Number(s.queue) || 0); });
    var el = document.getElementById("totalPlayers");
    if (el) el.textContent = tp;
  }
  // 点数抽稀: 超过 MAX_POINTS 时按等间隔抽样, 大幅降低 Chart.js 渲染压力
  // 2026-10-21: b1mo 有 42700 点, 抽稀到 3000 点, 保持首尾点与峰值点
  var TOTAL_MAX_POINTS = 3000;
  function decimatePoints(pts, maxPts) {
    var n = pts ? pts.length : 0;
    if (n <= maxPts) return pts || [];
    var step = n / maxPts;
    var out = [];
    var lastIdx = n - 1;
    for (var i = 0; i < maxPts; i++) {
      var idx = Math.floor(i * step);
      if (idx > lastIdx) idx = lastIdx;
      out.push(pts[idx]);
    }
    // 保尾点: 末点可能被抽样跳过, 补上以保持曲线右端完整
    if (out.length && out[out.length - 1] !== pts[lastIdx]) out.push(pts[lastIdx]);
    return out;
  }
  function renderTotalChart(points) {
    var cv = document.getElementById("totalChartCanvas");
    if (!cv) return;
    var opts = {
      type: "line",
      data: {
        datasets: [{
          label: "在线玩家",
          data: decimatePoints(points || [], TOTAL_MAX_POINTS).map(function (x) { return { x: x.x * 1000, y: x.y }; }),
          borderColor: "#67c23a",
          backgroundColor: "rgba(103,194,58,0.12)",
          fill: true, tension: 0.25, pointRadius: 0, borderWidth: 2
        }]
      },
      options: {
        responsive: true, maintainAspectRatio: false, animation: false,
        interaction: { mode: "index", intersect: false },
        parsing: false, normalized: true,
        plugins: { legend: { display: false }, tooltip: { mode: "index", intersect: false } },
        scales: {
          x: { type: "time", time: { tooltipFormat: "MM-dd HH:mm", displayFormats: { minute: "HH:mm", hour: "MM-dd HH:00", day: "MM-dd" } } },
          y: { beginAtZero: true, ticks: { precision: 0 }, title: { display: true, text: "人数" } }
        }
      }
    };
    if (state.totalChart) {
      state.totalChart.data = opts.data;
      state.totalChart.options = opts.options;
      state.totalChart.update("none");
    } else {
      state.totalChart = new Chart(cv.getContext("2d"), opts);
    }
  }
  function fetchTotal(span) {
    var spanKey = span || state.totalSpan || "b1h";
    state.totalSpan = spanKey;
    var sel = document.getElementById("tcSpan");
    if (sel) sel.value = spanKey;
    var msg = document.getElementById("tcMsg");
    if (msg) { msg.textContent = "加载中…"; msg.className = "tc-msg"; }
    fetch(STATS_API.replace("/stats", "/total") + "?timespan=" + spanKey, { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!state.totalVisible) return;
        if (!d || !d.ok) { if (msg) msg.textContent = (d && d.error) || "接口异常"; return; }
        var pts = d.series && d.series[0] ? d.series[0].points || [] : [];
        var peaks = d.peaks || {};
        function setPk(id, v) { var el = document.getElementById(id); if (el) el.textContent = (v == null ? "-" : v); }
        setPk("tcPeakH", peaks.b1h);
        setPk("tcPeak3d", peaks.b3d);
        setPk("tcPeak1mo", peaks.b1mo);
        renderTotalChart(pts);
        if (msg) { msg.textContent = "已加载 " + pts.length + " 个采样点（" + spanKey + "）· 每 30 秒自动刷新"; msg.className = "tc-msg ok"; }
      })
      .catch(function (e) { if (msg) msg.textContent = "加载失败：" + e.message; });
  }
  function toggleTotalCard(force) {
    var card = document.getElementById("totalCard");
    if (!card) return;
    var show = (force === true || force === false) ? force : card.hidden;
    card.hidden = !show;
    state.totalVisible = show;
    if (show) fetchTotal(state.totalSpan);
  }

  async function load() {
    try {
      var resp = await fetch(API, { cache: "no-store" });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      var data = await resp.json();
      state.servers = data.servers || [];
      if (!state.prefsApplied) {
        var prefs = loadPrefs();
        $("#fltOnline").checked = prefs.online;
        $("#fltNonEmpty").checked = prefs.nonEmpty;
        $("#fltFull").checked = prefs.full;
        $("#fltPw").checked = prefs.pw;
        $("#q").value = prefs.q;
        state.sortKey = prefs.sortKey;
        state.sortAsc = prefs.sortAsc;
        try { refreshSortArrows(); } catch (e) {}
        state.prefsApplied = true;
      }
      updateTotalPill();
      var online = state.servers.filter(function (s) { return s.online; }).length;
      $("#statusLine").textContent = "在线 " + online + " / 共 " + state.servers.length + " 台";
      $("#lastUpd").textContent = new Date((data.generated_at || 0) * 1000).toLocaleTimeString();
      buildRows();
      var qp = new URLSearchParams(location.search);
      var want = qp.has("stats") ? (qp.get("stats") || "") : null;
      if (want !== null && state.servers.length > 0) {
        var target = null;
        if (want && want !== "1") {
          target = state.servers.find(function (x) { return x.ip === want; });
        }
        if (!target) target = state.servers[0];
        openStats(target);
      }
    } catch (e) {
      $("#statusLine").textContent = "数据获取失败，" + e.message;
    }
  }

  // ============ 浅色/深色主题 ============
  var THEME_KEY = "s44-theme";
  function applyTheme(mode) {
    var dark;
    if (mode === "dark") dark = true;
    else if (mode === "light") dark = false;
    else dark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.setAttribute("data-theme", dark ? "dark" : "light");
    var btn = document.getElementById("themeBtn");
    if (btn) btn.textContent = dark ? "☾ 深色" : "☀ 浅色";
  }
  (function () {
    var saved = "auto";
    try { saved = localStorage.getItem(THEME_KEY) || "auto"; } catch (e) {}
    applyTheme(saved);
    var btn = document.getElementById("themeBtn");
    if (btn) {
      btn.addEventListener("click", function () {
        var cur = document.documentElement.getAttribute("data-theme");
        var next = cur === "dark" ? "light" : "dark";
        try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
        applyTheme(next);
      });
    }
  })();
  // ============ /主题 ============

  // ============ 日历事件（委托，面板每次重渲染都用得上） ============
  document.addEventListener("click", function (ev) {
    if (ev.target && ev.target.id === "cpCal") calOpen(ev.target);
  });
  var _calForm = document.getElementById("calForm");
  if (_calForm) _calForm.addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (calApply()) calClose();
  });
  var _calCancel = document.getElementById("calCancel");
  if (_calCancel) _calCancel.addEventListener("click", function (ev) { ev.preventDefault(); calClose(); });
  var _calDlg = document.getElementById("calDlg");
  if (_calDlg) _calDlg.addEventListener("click", function (ev) { if (ev.target === _calDlg) _calDlg.close(); });

  load();
  setInterval(load, REFRESH_MS);
  ensureWs();
})();


// ==================== S44 联动模块 (2026-09-16) ====================
(function () {
  "use strict";
  var COOKIE = "s44follow";
  var KEY = "s44-follow";
  var DOMAIN = "gt730.top";
  var CALC_URL = "https://psmc.gt730.top/";

  (function () {
    var st = document.createElement("style");
    st.textContent = [
      ".follow-btn.following { border-color:#e6a23c !important; color:#e6a23c !important; }",
      "#followBar { display:none; position:fixed; right:14px; bottom:14px; z-index:3000;",
      "  padding:8px 12px; border-radius:10px; font:500 13px \"Segoe UI\",system-ui,sans-serif;",
      "  background:#2d2d2d; color:#fff; box-shadow:0 2px 12px rgba(0,0,0,.45);",
      "  gap:8px; align-items:center; }",
      ":root[data-theme=\"light\"] #followBar { background:#ffffff; color:#1a1a1a; box-shadow:0 2px 12px rgba(0,0,0,.18); }",
      "#followBar button { border:0; cursor:pointer; padding:4px 10px; border-radius:6px; background:rgba(255,255,255,.12); }",
      ":root[data-theme=\"light\"] #followBar button { background:rgba(0,0,0,.06); }",
      "#followStop { color:#e16b6b !important; }",
      "#followGo { color:#409eff !important; }"
      ,
      "#followHelp { font-weight:700; }",
      "dialog#followHelpDlg { border:1px solid rgba(255,255,255,.15); border-radius:12px; padding:0; color:#fff; background:#2d2d2d; box-shadow:0 8px 28px rgba(0,0,0,.5); max-width:460px; width:calc(100vw - 56px); }",
      "dialog#followHelpDlg::backdrop { background: rgba(0,0,0,.45); }",
      ":root[data-theme=\"light\"] dialog#followHelpDlg { background:#ffffff; color:#1a1a1a; }",
      ".fh-head { display:flex; justify-content:space-between; align-items:center; padding:10px 14px; border-bottom:1px solid rgba(255,255,255,.12); font-weight:600; font-size:14px; }",
      ":root[data-theme=\"light\"] .fh-head { border-bottom-color: rgba(0,0,0,.1); }",
      ".fh-head button { border:0; background:none; color:inherit; font-size:20px; line-height:1; cursor:pointer; opacity:.7; }",
      ".fh-head button:hover { opacity:1; }",
      "dialog#followHelpDlg ol { margin:10px 8px 14px 24px; padding:0; font:13px/1.9 system-ui; color:inherit; }",
      "dialog#followHelpDlg li { margin-bottom:6px; }",
      "dialog#followHelpDlg .fh-foot { padding:0 14px 12px; font:12px system-ui; opacity:.65; }"
    ].join("\n");
    document.head.appendChild(st);
  })();

  function readFollow() {
    try {
      var raw = localStorage.getItem(KEY);
      if (raw) { var p = JSON.parse(raw); if (p && p.ip) return p; }
    } catch (e) {}
    try {
      var m = document.cookie.match(new RegExp("(?:^|;\\s*)" + COOKIE + "=([^;]*)"));
      if (m && m[1]) {
        var s = decodeURIComponent(m[1]);
        if (s.indexOf("{") === 0) { var q = JSON.parse(s); if (q && q.ip) return q; }
      }
    } catch (e) {}
    return null;
  }
  function writeFollow(f) {
    try { localStorage.setItem(KEY, JSON.stringify(f)); } catch (e) {}
    var exp = new Date(Date.now() + 365 * 24 * 3600 * 1000).toUTCString();
    document.cookie = COOKIE + "=" + encodeURIComponent(JSON.stringify(f)) +
      "; path=/; domain=." + DOMAIN + "; expires=" + exp + "; secure; SameSite=None";
  }
  function clearFollow() {
    try { localStorage.removeItem(KEY); } catch (e) {}
    document.cookie = COOKIE + "=; path=/; domain=." + DOMAIN +
      "; expires=Thu, 01 Jan 1970 00:00:00 GMT; secure; SameSite=None";
  }

  function ensureBar() {
    var bar = document.getElementById("followBar");
    if (bar) return bar;
    bar = document.createElement("div");
    bar.id = "followBar";
    bar.innerHTML = '<span id="followText"></span>' +
      '<button id="followGo">计算器</button>' +
      '<button id="followStop">停止跟随</button>';
    document.body.appendChild(bar);
    document.getElementById("followStop").addEventListener("click", function () {
      clearFollow();
      refreshFollow();
    });
    document.getElementById("followGo").addEventListener("click", function () {
      window.open(CALC_URL, "_blank");
    });
    return bar;
  }

  function refreshFollow() {
    var f = readFollow();
    var btns = Array.prototype.slice.call(document.querySelectorAll(".follow-btn"));
    if (!f || !f.ip) {
      btns.forEach(function (b) { b.textContent = "跟随"; b.classList.remove("following"); });
      var bar0 = document.getElementById("followBar");
      if (bar0) bar0.style.display = "none";
      return;
    }
    var bar = ensureBar();
    bar.style.display = "flex";
    var gp = f.game_port || "";
    document.getElementById("followText").textContent =
      "计算器跟随：" + f.ip + (gp ? ":" + gp : "") + (f.online ? "" : " \u00b7 当前离线");
    btns.forEach(function (b) {
      var hit = b.getAttribute("data-follow-ip") === f.ip &&
                String(b.getAttribute("data-follow-gp")) === String(gp);
      b.textContent = hit ? "跟随中" : "跟随";
      b.classList.toggle("following", hit);
    });
  }

  // ---- 联动教程（? 按钮 + dialog） ----
  function ensureHelp() {
    if (document.getElementById("followHelp")) return;
    var nav = document.getElementById("navHome");
    var btn = document.createElement("button");
    btn.id = "followHelp";
    btn.className = "mini";
    btn.type = "button";
    btn.textContent = "?";
    btn.title = "计算器联动使用说明（点击查看）";
    if (nav && nav.parentNode) nav.parentNode.insertBefore(btn, nav.nextSibling);
    else (document.querySelector(".head-right") || document.body).appendChild(btn);

    var dlg = document.createElement("dialog");
    dlg.id = "followHelpDlg";
    dlg.innerHTML = '<div class="fh-head">迫击炮计算器 × 服务器联动<button id="fhClose">\u00d7</button></div>' +
      "<ol>" +
      "<li>在任意服务器行的操作列点 <b>跟随</b>，浏览器会记住你的选择（每行按钮变“跟随中”）。</li>" +
      "<li>打开 <b>迫击炮计算器</b>（点底部状态条的“计算器”按钮直达），其地图会自动切换为该服务器当前地图。</li>" +
      "<li>服务器在游戏内换图后，计算器最迟约 <b>40 秒</b> 自动跟进（受 30 秒采集周期影响）。</li>" +
      "<li>点状态条的 <b>停止跟随</b> 即可解除；在计算器里手动选图同样会解除。</li>" +
      "<li>训练场 / 枪械游戏 / 沙盒等无对应地图时，计算器保持原图并提示。</li>" +
      "</ol>" +
      '<div class="fh-foot">提示：点击\u201c?\u201d可再次打开本说明。</div>';
    document.body.appendChild(dlg);
    btn.addEventListener("click", function (ev) {
      ev.preventDefault(); ev.stopPropagation();
      if (dlg.open) { dlg.close(); return; }
      dlg.showModal();
      if (window.anchorDlgTo) window.anchorDlgTo(dlg, btn);
    });
    document.getElementById("fhClose").addEventListener("click", function () { dlg.close(); });
    dlg.addEventListener("click", function (ev) { if (ev.target === dlg) dlg.close(); });
  }
  ensureHelp();

  window.followFns = {
    set: function (ip, gp, online) {
      writeFollow({ ip: ip, game_port: gp, online: !!online, ts: Date.now() });
      refreshFollow();
    }
  };

  // 列表每 10s 重渲染，按钮节点重建 -> 周期扫描恢复高亮
  setInterval(refreshFollow, 3000);
  refreshFollow();
})();
