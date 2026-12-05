/* ==========================================================================
   GPU Viewer — Frontend Application Logic (Zero-Build Vanilla JS)
   ========================================================================== */

(() => {
  'use strict';

  const DEFAULT_SETTINGS = {
    idle_vram_percent: 10,
    idle_util_percent: 10,
    high_temp_c: 80,
    busy_threshold_percent: 80,
    refresh_interval_sec: 10,
    notify_on_idle: false,
    sound_on_idle: false,
  };

  const MOOD_META = {
    idle_available: {
      emoji: '😊',
      label: '有空卡可抢',
      stamp: 'IDLE READY',
    },
    training: {
      emoji: '💪',
      label: '全员炼丹中',
      stamp: 'TRAINING',
    },
    high_temp: {
      emoji: '🥵',
      label: '显卡高温预警',
      stamp: 'HIGH TEMP',
    },
    all_offline: {
      emoji: '😴',
      label: '全部离线',
      stamp: 'OFFLINE',
    },
  };

  const GPU_STAMP_MAP = {
    idle: 'IDLE',
    light: 'LIGHT',
    busy: 'BUSY',
    hot: 'HIGH TEMP',
  };

  const state = {
    statusData: null,
    serversMeta: [],
    settings: { ...DEFAULT_SETTINGS },
    settingsMutationSeq: 0,
    settingsInFlight: 0,
    settingsLatestPutId: 0,
    filters: {
      group: 'all',
      onlyIdle: false,
      search: '',
    },
    polling: {
      paused: false,
      isFetching: false,
      pollSeq: 0,
      timerId: null,
      pendingRefresh: false,
    },
    alerts: {
      hasBaseline: false,
      prevIdleKeys: new Set(),
      audioCtx: null,
    },
    modal: {
      sessionSeq: 0,
      editingServerId: null,
      authType: 'password',
      deletingServerId: null,
    },
  };

  // DOM References
  const el = {
    mascotFrame: document.getElementById('mascotFrame'),
    moodBadgeIcon: document.getElementById('moodBadgeIcon'),
    clusterMoodPill: document.getElementById('clusterMoodPill'),
    moodEmoji: document.getElementById('moodEmoji'),
    moodLabel: document.getElementById('moodLabel'),
    moodStamp: document.getElementById('moodStamp'),

    toggleNotifyBtn: document.getElementById('toggleNotifyBtn'),
    notifyStateBadge: document.getElementById('notifyStateBadge'),
    toggleSoundBtn: document.getElementById('toggleSoundBtn'),
    soundStateBadge: document.getElementById('soundStateBadge'),
    openSettingsBtn: document.getElementById('openSettingsBtn'),
    openSshImportBtn: document.getElementById('openSshImportBtn'),
    openAddServerBtn: document.getElementById('openAddServerBtn'),

    kpiOnlineServers: document.getElementById('kpiOnlineServers'),
    kpiOfflineSub: document.getElementById('kpiOfflineSub'),
    kpiTotalGpus: document.getElementById('kpiTotalGpus'),
    kpiIdleGpus: document.getElementById('kpiIdleGpus'),
    kpiBusyGpus: document.getElementById('kpiBusyGpus'),
    kpiHighTempGpus: document.getElementById('kpiHighTempGpus'),
    liveIndicator: document.getElementById('liveIndicator'),
    pollingStatusText: document.getElementById('pollingStatusText'),
    lastUpdatedText: document.getElementById('lastUpdatedText'),

    groupPills: document.getElementById('groupPills'),
    filterAllBtn: document.getElementById('filterAllBtn'),
    filterIdleBtn: document.getElementById('filterIdleBtn'),
    searchInput: document.getElementById('searchInput'),
    clearSearchBtn: document.getElementById('clearSearchBtn'),
    refreshIntervalSelect: document.getElementById('refreshIntervalSelect'),
    pauseRefreshBtn: document.getElementById('pauseRefreshBtn'),
    pauseBtnIcon: document.getElementById('pauseBtnIcon'),
    pauseBtnText: document.getElementById('pauseBtnText'),
    refreshNowBtn: document.getElementById('refreshNowBtn'),
    refreshBtnIcon: document.getElementById('refreshBtnIcon'),
    refreshBtnText: document.getElementById('refreshBtnText'),

    serverList: document.getElementById('serverList'),
    emptyState: document.getElementById('emptyState'),
    emptyEmoji: document.getElementById('emptyEmoji'),
    emptyTitle: document.getElementById('emptyTitle'),
    emptyDesc: document.getElementById('emptyDesc'),
    emptyAddServerBtn: document.getElementById('emptyAddServerBtn'),
    emptyResetFilterBtn: document.getElementById('emptyResetFilterBtn'),

    // Server Modal
    serverModal: document.getElementById('serverModal'),
    serverModalTitle: document.getElementById('serverModalTitle'),
    closeServerModalBtn: document.getElementById('closeServerModalBtn'),
    serverForm: document.getElementById('serverForm'),
    sshPasteInput: document.getElementById('sshPasteInput'),
    parseSshBtn: document.getElementById('parseSshBtn'),
    parseSshFeedback: document.getElementById('parseSshFeedback'),
    srvNameInput: document.getElementById('srvNameInput'),
    srvGroupInput: document.getElementById('srvGroupInput'),
    srvHostInput: document.getElementById('srvHostInput'),
    srvPortInput: document.getElementById('srvPortInput'),
    srvUsernameInput: document.getElementById('srvUsernameInput'),
    authTabPassword: document.getElementById('authTabPassword'),
    authTabKey: document.getElementById('authTabKey'),
    passwordAuthPanel: document.getElementById('passwordAuthPanel'),
    keyAuthPanel: document.getElementById('keyAuthPanel'),
    srvPasswordInput: document.getElementById('srvPasswordInput'),
    togglePwdVisBtn: document.getElementById('togglePwdVisBtn'),
    passwordHint: document.getElementById('passwordHint'),
    srvKeyPathInput: document.getElementById('srvKeyPathInput'),
    srvKeyPassphraseInput: document.getElementById('srvKeyPassphraseInput'),
    passphraseHint: document.getElementById('passphraseHint'),
    serverFormError: document.getElementById('serverFormError'),
    testConnResult: document.getElementById('testConnResult'),
    testConnBtn: document.getElementById('testConnBtn'),
    cancelServerBtn: document.getElementById('cancelServerBtn'),
    saveServerBtn: document.getElementById('saveServerBtn'),

    // Settings Modal
    settingsModal: document.getElementById('settingsModal'),
    closeSettingsModalBtn: document.getElementById('closeSettingsModalBtn'),
    settingsForm: document.getElementById('settingsForm'),
    idleVramInput: document.getElementById('idleVramInput'),
    idleUtilInput: document.getElementById('idleUtilInput'),
    busyThresholdInput: document.getElementById('busyThresholdInput'),
    highTempInput: document.getElementById('highTempInput'),
    settingsFormError: document.getElementById('settingsFormError'),
    resetSettingsDefaultBtn: document.getElementById('resetSettingsDefaultBtn'),

    // SSH Config Import Modal
    sshImportModal: document.getElementById('sshImportModal'),
    sshImportPathHint: document.getElementById('sshImportPathHint'),
    closeSshImportModalBtn: document.getElementById('closeSshImportModalBtn'),
    sshImportList: document.getElementById('sshImportList'),
    sshImportError: document.getElementById('sshImportError'),
    rescanSshConfigBtn: document.getElementById('rescanSshConfigBtn'),
    cancelSshImportBtn: document.getElementById('cancelSshImportBtn'),
    confirmSshImportBtn: document.getElementById('confirmSshImportBtn'),
    cancelSettingsBtn: document.getElementById('cancelSettingsBtn'),
    saveSettingsBtn: document.getElementById('saveSettingsBtn'),

    // Delete Modal
    deleteModal: document.getElementById('deleteModal'),
    closeDeleteModalBtn: document.getElementById('closeDeleteModalBtn'),
    deleteServerName: document.getElementById('deleteServerName'),
    deleteModalError: document.getElementById('deleteModalError'),
    cancelDeleteBtn: document.getElementById('cancelDeleteBtn'),
    confirmDeleteBtn: document.getElementById('confirmDeleteBtn'),

    toastContainer: document.getElementById('toastContainer'),
  };

  // =========================================================================
  // Utilities: Escaping, Formatting, Feedback & API Client
  // =========================================================================

  function escapeHtml(value) {
    if (value === null || value === undefined) return '';
    return String(value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function toFiniteNumber(val) {
    if (val === null || val === undefined || typeof val === 'boolean') return null;
    if (typeof val === 'string' && val.trim() === '') return null;
    const num = Number(val);
    return Number.isFinite(num) ? num : null;
  }

  function formatNumber(val, decimals = 1) {
    const num = toFiniteNumber(val);
    if (num === null) {
      return 'N/A';
    }
    if (Number.isInteger(num)) return String(num);
    return num.toFixed(decimals);
  }

  function formatPower(val) {
    const num = toFiniteNumber(val);
    if (num === null) {
      return 'N/A';
    }
    return Number.isInteger(num) ? String(num) : num.toFixed(1);
  }

  function formatVram(mb) {
    const num = toFiniteNumber(mb);
    if (num === null) {
      return 'N/A';
    }
    if (num >= 1024) {
      return `${(num / 1024).toFixed(1)} GiB`;
    }
    return `${Math.round(num)} MiB`;
  }

  function formatTime(isoStr) {
    if (!isoStr) {
      return new Date().toLocaleTimeString('zh-CN', { hour12: false });
    }
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) {
      return String(isoStr);
    }
    return dt.toLocaleTimeString('zh-CN', { hour12: false });
  }

  function setInlineFeedback(node, type, message) {
    if (!node) return;
    if (!message) {
      node.hidden = true;
      node.textContent = '';
      node.className = 'inline-feedback';
      return;
    }
    node.hidden = false;
    node.textContent = message;
    node.className = `inline-feedback is-${type}`;
  }

  function showToast(message, type = 'info') {
    const toast = document.createElement('div');
    toast.className = `toast${type === 'success' ? ' is-success' : type === 'error' ? ' is-error' : ''}`;
    toast.textContent = message;
    el.toastContainer.appendChild(toast);
    setTimeout(() => {
      if (toast.parentNode) {
        toast.parentNode.removeChild(toast);
      }
    }, 3200);
  }

  async function apiJson(url, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body !== undefined && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json; charset=utf-8';
    }
    const res = await fetch(url, {
      cache: 'no-store',
      ...options,
      headers,
    });
    let payload = null;
    try {
      payload = await res.json();
    } catch (_err) {
      payload = null;
    }
    if (!res.ok || !payload || payload.ok === false) {
      const errMsg =
        payload && payload.error && payload.error.message
          ? payload.error.message
          : `请求失败 (HTTP ${res.status})`;
      const err = new Error(errMsg);
      err.status = res.status;
      err.code = payload && payload.error ? payload.error.code : 'HTTP_ERROR';
      throw err;
    }
    return payload;
  }

  async function copyToClipboard(text) {
    if (!text) return false;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(text);
        return true;
      }
    } catch (_err) {
      // Fallback below
    }
    try {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.left = '-9999px';
      ta.style.top = '0';
      document.body.appendChild(ta);
      ta.select();
      const ok = document.execCommand('copy');
      document.body.removeChild(ta);
      return Boolean(ok);
    } catch (_err) {
      return false;
    }
  }

  // =========================================================================
  // Client-Side Quick SSH Command Parser (mirrors ssh_monitor.parse_ssh_command)
  // =========================================================================

  const LEADING_SSH_EXEC_RE =
    /^(?:"[^"]*?[\\/]ssh\.exe"|'[^']*?[\\/]ssh\.exe'|[^\s"']*?[\\/]ssh\.exe|ssh\.exe|ssh)(?=\s|$)/i;

  function parseStrictPort(raw) {
    if (raw === null || raw === undefined) return null;
    const s = String(raw).trim();
    if (!/^\d+$/.test(s)) return null;
    const p = Number(s);
    return Number.isInteger(p) && p >= 1 && p <= 65535 ? p : null;
  }

  function tokenizeShellLike(raw) {
    const cleaned = raw.replace(/\\\r?\n/g, ' ').replace(/[\r\n]+/g, ' ').trim();
    const tokens = [];
    let current = '';
    let hasToken = false;
    let quote = null;
    for (let i = 0; i < cleaned.length; i += 1) {
      const ch = cleaned[i];
      if (quote === "'") {
        if (ch === "'") {
          quote = null;
        } else {
          current += ch;
        }
      } else if (quote === '"') {
        if (ch === '"') {
          quote = null;
        } else if (
          ch === '\\' &&
          i + 1 < cleaned.length &&
          (cleaned[i + 1] === '"' || cleaned[i + 1] === '\\')
        ) {
          i += 1;
          current += cleaned[i];
        } else {
          current += ch;
        }
      } else if (ch === '\\') {
        if (i + 1 >= cleaned.length) {
          return null;
        }
        i += 1;
        current += cleaned[i];
        hasToken = true;
      } else if (ch === '"' || ch === "'") {
        quote = ch;
        hasToken = true;
      } else if (/\s/.test(ch)) {
        if (hasToken) {
          tokens.push(current);
          current = '';
          hasToken = false;
        }
      } else {
        current += ch;
        hasToken = true;
      }
    }
    if (quote) return null;
    if (hasToken) tokens.push(current);
    return tokens;
  }

  function quickParseSsh(rawCommand) {
    if (!rawCommand || typeof rawCommand !== 'string') return null;

    let cleaned = rawCommand.replace(/\\\r?\n/g, ' ').replace(/[\r\n]+/g, ' ').trim();
    if (!cleaned) return null;

    if (
      cleaned.length >= 2 &&
      cleaned[0] === cleaned[cleaned.length - 1] &&
      (cleaned[0] === "'" || cleaned[0] === '"')
    ) {
      const outerTokens = tokenizeShellLike(cleaned);
      if (outerTokens && outerTokens.length === 1) {
        const innerCandidate = cleaned.slice(1, -1).trim();
        if (/\s/.test(innerCandidate) || LEADING_SSH_EXEC_RE.test(innerCandidate)) {
          cleaned = innerCandidate;
          if (!cleaned) return null;
        }
      }
    }

    let strippedExec = false;
    const execMatch = LEADING_SSH_EXEC_RE.exec(cleaned);
    if (execMatch) {
      cleaned = cleaned.slice(execMatch[0].length).trimStart();
      strippedExec = true;
    }
    if (!cleaned) return null;

    let tokens = tokenizeShellLike(cleaned);
    if (!tokens || tokens.length === 0) return null;

    if (!strippedExec) {
      const firstNorm = tokens[0].replace(/\\/g, '/');
      const firstBase = firstNorm.slice(firstNorm.lastIndexOf('/') + 1).toLowerCase();
      if (firstBase === 'ssh' || firstBase === 'ssh.exe') {
        tokens = tokens.slice(1);
      }
    }
    if (tokens.length === 0) return null;

    let explicitPort = null;
    let flagUser = null;
    let target = null;
    const flagsWithVal = new Set([
      '-b', '-c', '-D', '-E', '-e', '-F', '-I', '-i', '-J', '-L', '-l', '-m',
      '-O', '-o', '-p', '-Q', '-R', '-S', '-W', '-w',
    ]);

    let idx = 0;
    while (idx < tokens.length) {
      const tok = tokens[idx];
      if (tok === '--') {
        if (idx + 1 < tokens.length && target === null) {
          target = tokens[idx + 1];
        }
        break;
      }
      if (tok === '-p') {
        if (idx + 1 >= tokens.length) return null;
        explicitPort = parseStrictPort(tokens[idx + 1]);
        if (explicitPort === null) return null;
        idx += 2;
        continue;
      }
      if (tok.startsWith('-p') && tok.length > 2) {
        explicitPort = parseStrictPort(tok.slice(2));
        if (explicitPort === null) return null;
        idx += 1;
        continue;
      }
      if (tok === '-l') {
        if (idx + 1 >= tokens.length) return null;
        flagUser = tokens[idx + 1].trim();
        if (!flagUser) return null;
        idx += 2;
        continue;
      }
      if (tok.startsWith('-l') && tok.length > 2) {
        flagUser = tok.slice(2).trim();
        if (!flagUser) return null;
        idx += 1;
        continue;
      }
      if (flagsWithVal.has(tok)) {
        if (idx + 1 >= tokens.length) return null;
        idx += 2;
        continue;
      }
      if (tok.length > 2 && flagsWithVal.has(tok.slice(0, 2))) {
        idx += 1;
        continue;
      }
      if (tok.startsWith('-') && tok.length > 1) {
        idx += 1;
        continue;
      }
      if (target === null) {
        target = tok;
      }
      idx += 1;
    }

    if (!target) return null;

    let username = '';
    let hostPart = target;
    if (target.includes('@')) {
      const atIdx = target.indexOf('@');
      username = target.slice(0, atIdx);
      hostPart = target.slice(atIdx + 1);
    } else {
      username = flagUser || '';
    }

    username = username.trim();
    hostPart = hostPart.trim();
    if (!username || /\s/.test(username)) return null;

    let host = '';
    let inlinePort = null;
    if (hostPart.startsWith('[')) {
      const mBracket = /^\[([^\]]+)\](?::(.*))?$/.exec(hostPart);
      if (!mBracket) return null;
      host = mBracket[1].trim();
      if (mBracket[2] !== undefined) {
        inlinePort = parseStrictPort(mBracket[2]);
        if (inlinePort === null) return null;
      }
    } else if (hostPart.includes('[') || hostPart.includes(']')) {
      return null;
    } else if ((hostPart.match(/:/g) || []).length === 1) {
      const colonIdx = hostPart.indexOf(':');
      host = hostPart.slice(0, colonIdx).trim();
      inlinePort = parseStrictPort(hostPart.slice(colonIdx + 1));
      if (inlinePort === null) return null;
    } else {
      host = hostPart;
    }

    if (!host || /\s/.test(host)) return null;

    const port = explicitPort !== null ? explicitPort : inlinePort !== null ? inlinePort : 22;
    if (!Number.isInteger(port) || port < 1 || port > 65535) return null;

    return {
      host,
      port,
      username,
      ssh_command: port === 22 ? `ssh ${username}@${host}` : `ssh -p ${port} ${username}@${host}`,
    };
  }

  // =========================================================================
  // Audio Chime & Desktop Notification (Transition-Only & Headless-Safe)
  // =========================================================================

  function playSoftChime() {
    try {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (!AudioCtx) return;
      if (!state.alerts.audioCtx) {
        state.alerts.audioCtx = new AudioCtx();
      }
      const ctx = state.alerts.audioCtx;
      if (ctx.state === 'suspended' && typeof ctx.resume === 'function') {
        ctx.resume().catch(() => {});
      }
      const now = ctx.currentTime;
      const notes = [523.25, 659.25]; // C5 -> E5 warm chime
      notes.forEach((freq, i) => {
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = 'sine';
        osc.frequency.setValueAtTime(freq, now + i * 0.11);
        gain.gain.setValueAtTime(0.0001, now + i * 0.11);
        gain.gain.exponentialRampToValueAtTime(0.07, now + i * 0.11 + 0.025);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + i * 0.11 + 0.24);
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now + i * 0.11);
        osc.stop(now + i * 0.11 + 0.26);
      });
    } catch (_err) {
      // Safe no-op in headless/restricted browsers
    }
  }

  function checkIdleTransitions(servers) {
    const currentIdle = new Map();
    (servers || []).forEach((srv) => {
      if (!srv || !srv.online || !Array.isArray(srv.gpus)) return;
      srv.gpus.forEach((gpu) => {
        if (gpu && gpu.status === 'idle') {
          const key = `${srv.id}::${gpu.index}`;
          currentIdle.set(key, {
            serverName: srv.name || srv.host,
            gpuIndex: gpu.index,
            gpuName: gpu.name || 'GPU',
          });
        }
      });
    });

    if (!state.alerts.hasBaseline) {
      state.alerts.prevIdleKeys = new Set(currentIdle.keys());
      state.alerts.hasBaseline = true;
      return;
    }

    const newlyIdle = [];
    for (const [key, info] of currentIdle.entries()) {
      if (!state.alerts.prevIdleKeys.has(key)) {
        newlyIdle.push(info);
      }
    }
    state.alerts.prevIdleKeys = new Set(currentIdle.keys());

    if (newlyIdle.length === 0) return;

    if (state.settings.sound_on_idle) {
      playSoftChime();
    }

    if (state.settings.notify_on_idle) {
      try {
        if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
          const first = newlyIdle[0];
          const body =
            newlyIdle.length === 1
              ? `${first.serverName} 的 GPU ${first.gpuIndex} (${first.gpuName}) 现已空闲可抢！`
              : `共 ${newlyIdle.length} 张 GPU 现已空闲可抢（如 ${first.serverName} GPU ${first.gpuIndex}）`;
          new Notification('🐾 GPU Viewer — 发现空闲显卡！', { body });
        }
      } catch (_err) {
        // Ignore Notification errors in headless/restricted environments
      }
    }
  }

  // =========================================================================
  // Rendering
  // =========================================================================

  function renderSettingsControls() {
    const notifyOn = Boolean(state.settings.notify_on_idle);
    el.toggleNotifyBtn.setAttribute('aria-pressed', String(notifyOn));
    el.toggleNotifyBtn.classList.toggle('is-active', notifyOn);
    el.notifyStateBadge.textContent = notifyOn ? '开' : '关';

    const soundOn = Boolean(state.settings.sound_on_idle);
    el.toggleSoundBtn.setAttribute('aria-pressed', String(soundOn));
    el.toggleSoundBtn.classList.toggle('is-active', soundOn);
    el.soundStateBadge.textContent = soundOn ? '开' : '关';

    const intervalStr = String(state.settings.refresh_interval_sec ?? 10);
    if ([...el.refreshIntervalSelect.options].some((opt) => opt.value === intervalStr)) {
      el.refreshIntervalSelect.value = intervalStr;
    }

    renderPollingIndicator();
  }

  function renderPollingIndicator() {
    const interval = Number(state.settings.refresh_interval_sec ?? 10);
    const paused = state.polling.paused;
    const fetching = state.polling.isFetching;

    el.pauseRefreshBtn.setAttribute('aria-pressed', String(paused));
    el.pauseBtnIcon.textContent = paused ? '▶️' : '⏸️';
    el.pauseBtnText.textContent = paused ? '继续' : '暂停';

    el.refreshBtnIcon.classList.toggle('is-spinning', fetching);
    el.refreshNowBtn.disabled = fetching;

    el.liveIndicator.classList.remove('is-paused', 'is-manual', 'is-fetching');
    if (fetching) {
      el.liveIndicator.classList.add('is-fetching');
      el.pollingStatusText.textContent = '正在采集服务器状态...';
    } else if (paused) {
      el.liveIndicator.classList.add('is-paused');
      el.pollingStatusText.textContent = '自动刷新已暂停';
    } else if (interval === 0) {
      el.liveIndicator.classList.add('is-manual');
      el.pollingStatusText.textContent = '手动刷新模式';
    } else {
      el.pollingStatusText.textContent = `每 ${interval} 秒自动刷新`;
    }
  }

  function renderSummaryAndMood(statusData) {
    const summary = (statusData && statusData.summary) || {
      total_servers: 0,
      online_servers: 0,
      offline_servers: 0,
      total_gpus: 0,
      idle_gpus: 0,
      busy_gpus: 0,
      high_temp_gpus: 0,
      cluster_mood: 'all_offline',
    };

    const onlineServers = toFiniteNumber(summary.online_servers) ?? 0;
    const totalServers = toFiniteNumber(summary.total_servers) ?? 0;
    const offlineServers = toFiniteNumber(summary.offline_servers) ?? 0;
    const totalGpus = toFiniteNumber(summary.total_gpus) ?? 0;
    const idleGpus = toFiniteNumber(summary.idle_gpus) ?? 0;
    const busyGpus = toFiniteNumber(summary.busy_gpus) ?? 0;
    const highTempGpus = toFiniteNumber(summary.high_temp_gpus) ?? 0;

    el.kpiOnlineServers.textContent = `${onlineServers} / ${totalServers}`;
    el.kpiOfflineSub.textContent = `离线 ${offlineServers} 台`;
    el.kpiTotalGpus.textContent = String(totalGpus);
    el.kpiIdleGpus.textContent = String(idleGpus);
    el.kpiBusyGpus.textContent = String(busyGpus);
    el.kpiHighTempGpus.textContent = String(highTempGpus);

    const moodKey = MOOD_META[summary.cluster_mood] ? summary.cluster_mood : 'all_offline';
    const mood = MOOD_META[moodKey];
    el.clusterMoodPill.className = `cluster-mood-pill mood-${moodKey}`;
    el.clusterMoodPill.setAttribute('data-mood', moodKey);
    el.mascotFrame.className = `mascot-frame mood-${moodKey}`;
    el.moodBadgeIcon.textContent = mood.emoji;
    el.moodEmoji.textContent = mood.emoji;
    el.moodLabel.textContent = mood.label;
    el.moodStamp.textContent = mood.stamp;

    if (statusData && statusData.timestamp) {
      el.lastUpdatedText.textContent = formatTime(statusData.timestamp);
    }
  }

  function renderGroupPills(servers) {
    const groups = [];
    const seen = new Set();
    (servers || []).forEach((srv) => {
      const grp = (srv.group || '默认分组').trim() || '默认分组';
      if (!seen.has(grp)) {
        seen.add(grp);
        groups.push(grp);
      }
    });

    if (state.filters.group !== 'all' && !seen.has(state.filters.group)) {
      state.filters.group = 'all';
    }

    const pills = [
      `<button type="button" class="pill-btn${state.filters.group === 'all' ? ' is-active' : ''}" data-group="all">全部</button>`,
      ...groups.map((grp) => {
        const active = state.filters.group === grp ? ' is-active' : '';
        return `<button type="button" class="pill-btn${active}" data-group="${escapeHtml(grp)}">${escapeHtml(grp)}</button>`;
      }),
    ];
    el.groupPills.innerHTML = pills.join('');
  }

  function serverMatchesSearch(srv, kw) {
    if (!kw) return true;
    const haystack = [srv.name, srv.host, srv.group, srv.username, srv.ssh_command];
    if (Array.isArray(srv.gpus)) {
      srv.gpus.forEach((gpu) => {
        haystack.push(gpu.name);
        if (Array.isArray(gpu.processes)) {
          gpu.processes.forEach((proc) => {
            haystack.push(proc.user, proc.command);
          });
        }
      });
    }
    return haystack.some((item) => item && String(item).toLowerCase().includes(kw));
  }

  function getFilteredServers(servers) {
    const kw = state.filters.search.trim().toLowerCase();
    return (servers || []).filter((srv) => {
      const grp = (srv.group || '默认分组').trim() || '默认分组';
      if (state.filters.group !== 'all' && grp !== state.filters.group) {
        return false;
      }
      if (state.filters.onlyIdle && !((toFiniteNumber(srv.idle_gpus) ?? 0) > 0)) {
        return false;
      }
      if (!serverMatchesSearch(srv, kw)) {
        return false;
      }
      return true;
    });
  }

  function renderHostMetrics(hostMetrics) {
    if (!hostMetrics) return '';

    const cpuNum = toFiniteNumber(hostMetrics.cpu_percent);
    const cpuStr = cpuNum !== null ? `${formatNumber(cpuNum, 1)}%` : 'N/A';

    let ramStr = 'N/A';
    const memUsed = toFiniteNumber(hostMetrics.memory_used_mb);
    const memTotal = toFiniteNumber(hostMetrics.memory_total_mb);
    if (memUsed !== null && memTotal !== null) {
      const usedGb = (memUsed / 1024).toFixed(1);
      const totalGb = (memTotal / 1024).toFixed(1);
      const memPct = toFiniteNumber(hostMetrics.memory_percent);
      const pct = memPct !== null ? ` (${formatNumber(memPct, 1)}%)` : '';
      ramStr = `${usedGb} / ${totalGb} GiB${pct}`;
    }

    const disksHtml =
      Array.isArray(hostMetrics.disks) && hostMetrics.disks.length > 0
        ? hostMetrics.disks
            .map((disk) => {
              const pct = toFiniteNumber(disk.used_percent);
              const cls = pct !== null && pct >= 95 ? ' is-danger' : pct !== null && pct >= 85 ? ' is-warn' : '';
              const freeNum = toFiniteNumber(disk.free_gb);
              const totalNum = toFiniteNumber(disk.total_gb);
              const freeStr = freeNum !== null ? `${formatNumber(freeNum, 1)}G` : 'N/A';
              const totalStr = totalNum !== null ? `${formatNumber(totalNum, 1)}G` : 'N/A';
              const pctStr = pct !== null ? ` (${formatNumber(pct, 1)}%)` : '';
              return `<span class="host-chip${cls}"><span class="host-chip-label">💾 ${escapeHtml(disk.mount)}</span><span>余 ${escapeHtml(freeStr)} / ${escapeHtml(totalStr)}${escapeHtml(pctStr)}</span></span>`;
            })
            .join('')
        : '';

    return `
      <div class="host-metrics-strip">
        <span class="host-chip"><span class="host-chip-label">🧠 CPU</span><span>${escapeHtml(cpuStr)}</span></span>
        <span class="host-chip"><span class="host-chip-label">📦 内存</span><span>${escapeHtml(ramStr)}</span></span>
        ${disksHtml}
      </div>
    `;
  }

  function renderGpuCard(gpu) {
    const status = GPU_STAMP_MAP[gpu.status] ? gpu.status : 'light';
    const stamp = GPU_STAMP_MAP[status];
    const statusLabel = gpu.status_label || stamp;
    const badgeCls = `badge-${status}`;

    const vramUsed = toFiniteNumber(gpu.memory_used_mb);
    const vramTotal = toFiniteNumber(gpu.memory_total_mb);
    const hasVram = vramUsed !== null && vramTotal !== null;
    const vramText = hasVram
      ? `${formatVram(vramUsed)} / ${formatVram(vramTotal)}`
      : 'N/A';
    const vramPct = toFiniteNumber(gpu.memory_percent);
    const vramPctNum = vramPct !== null ? Math.max(0, Math.min(100, vramPct)) : 0;
    const vramPctText = vramPct !== null ? `${formatNumber(vramPct, 1)}%` : 'N/A';
    const isZeroWidth = vramPctNum <= 0;

    const utilNum = toFiniteNumber(gpu.utilization_gpu);
    const tempNum = toFiniteNumber(gpu.temperature_gpu);
    const utilText = utilNum !== null ? `${formatNumber(utilNum, 0)}%` : 'N/A';
    const tempText = tempNum !== null ? `${formatNumber(tempNum, 0)}°C` : 'N/A';

    const powerDraw = toFiniteNumber(gpu.power_draw_w);
    const powerLimit = toFiniteNumber(gpu.power_limit_w);
    let powerText = 'N/A';
    if (powerDraw !== null || powerLimit !== null) {
      const draw = powerDraw !== null ? `${formatPower(powerDraw)}W` : 'N/A';
      const limit = powerLimit !== null ? `${formatPower(powerLimit)}W` : 'N/A';
      powerText = `${draw} / ${limit}`;
    }

    const procs = Array.isArray(gpu.processes) ? gpu.processes : [];
    const processBodyHtml =
      procs.length === 0
        ? `<div class="process-empty">暂无占用显存的进程 ✨</div>`
        : `
          <div class="process-table-wrap">
            <table class="process-table">
              <thead>
                <tr>
                  <th>用户名</th>
                  <th>PID</th>
                  <th>显存</th>
                  <th>命令摘要</th>
                </tr>
              </thead>
              <tbody>
                ${procs
                  .map((proc) => {
                    const procMem = toFiniteNumber(proc.used_memory_mb);
                    const memStr = procMem !== null ? `${formatNumber(procMem, 1)} MiB` : 'N/A';
                    const cmd = proc.command || '(unknown)';
                    return `
                      <tr>
                        <td class="proc-user">${escapeHtml(proc.user || 'unknown')}</td>
                        <td class="proc-pid">${escapeHtml(proc.pid)}</td>
                        <td class="proc-mem">${escapeHtml(memStr)}</td>
                        <td class="proc-cmd" title="${escapeHtml(cmd)}">${escapeHtml(cmd)}</td>
                      </tr>
                    `;
                  })
                  .join('')}
              </tbody>
            </table>
          </div>
        `;

    return `
      <article class="gpu-card status-${escapeHtml(status)}">
        <div class="gpu-top">
          <div class="gpu-id-block">
            <div class="gpu-index font-display">GPU ${escapeHtml(gpu.index)}</div>
            <div class="gpu-model">${escapeHtml(gpu.name || 'NVIDIA GPU')}</div>
          </div>
          <div class="gpu-badges">
            <span class="gpu-stamp font-display ${badgeCls}">${escapeHtml(stamp)}</span>
            <span class="gpu-status-cn ${badgeCls}">${escapeHtml(statusLabel)}</span>
          </div>
        </div>

        <div class="vram-block">
          <div class="vram-header">
            <span class="vram-label">显存占用</span>
            <div class="vram-numbers">
              <span class="vram-big font-display">${escapeHtml(vramPctText)}</span>
              <span class="vram-unit">${escapeHtml(vramText)}</span>
            </div>
          </div>
          <div class="vram-track" role="progressbar" aria-valuenow="${vramPctNum}" aria-valuemin="0" aria-valuemax="100">
            <div class="vram-fill is-${escapeHtml(status)}${isZeroWidth ? ' is-zero' : ''}" style="width: ${vramPctNum}%"></div>
          </div>
        </div>

        <div class="gpu-metrics-row">
          <div class="metric-box">
            <span class="metric-label">核心利用率</span>
            <span class="metric-val font-display">${escapeHtml(utilText)}</span>
          </div>
          <div class="metric-box">
            <span class="metric-label">核心温度</span>
            <span class="metric-val font-display">${escapeHtml(tempText)}</span>
          </div>
          <div class="metric-box">
            <span class="metric-label">实时功耗</span>
            <span class="metric-val metric-power">${escapeHtml(powerText)}</span>
          </div>
        </div>

        <div class="process-section">
          <div class="process-header">
            <span>👀 谁在跑</span>
            <span>${procs.length} 个进程</span>
          </div>
          ${processBodyHtml}
        </div>
      </article>
    `;
  }

  function renderServerCard(srv) {
    const isOnline = Boolean(srv.online);
    const latencyNum = toFiniteNumber(srv.latency_ms);
    const latencyText = latencyNum !== null ? `${formatNumber(latencyNum, 1)} ms` : '—';
    const idleCount = toFiniteNumber(srv.idle_gpus) ?? 0;
    const totalCount = toFiniteNumber(srv.total_gpus) ?? 0;
    const hasError = typeof srv.error === 'string' && srv.error.trim().length > 0;
    const sshCmd =
      srv.ssh_command ||
      (Number(srv.port) === 22
        ? `ssh ${srv.username}@${srv.host}`
        : `ssh -p ${srv.port} ${srv.username}@${srv.host}`);

    const errorBannerHtml = hasError
      ? `<div class="server-error-banner" role="alert"><span aria-hidden="true">⚠️</span><span>${escapeHtml(srv.error)}</span></div>`
      : '';

    const gpusHtml =
      Array.isArray(srv.gpus) && srv.gpus.length > 0
        ? `<div class="gpu-grid">${srv.gpus.map(renderGpuCard).join('')}</div>`
        : isOnline && !hasError
        ? `<div class="gpu-empty-note">未检测到可用 GPU 设备</div>`
        : '';

    return `
      <article class="server-card sticker-card${isOnline ? '' : ' is-offline'}" data-server-id="${escapeHtml(srv.id)}">
        <div class="server-header">
          <div class="server-title-block">
            <div class="server-title-row">
              <h2 class="server-name">${escapeHtml(srv.name || srv.host)}</h2>
              <span class="group-badge">${escapeHtml(srv.group || '默认分组')}</span>
              <span class="status-pill ${isOnline ? 'is-online' : 'is-offline'}">
                <span>${isOnline ? '在线' : '离线'}</span>
                <span class="status-stamp">${isOnline ? 'ONLINE' : 'OFFLINE'}</span>
              </span>
              <span class="latency-pill">⏱️ ${escapeHtml(latencyText)}</span>
              <span class="idle-count-pill${idleCount > 0 ? ' has-idle' : ''}">
                💤 ${escapeHtml(idleCount)} / ${escapeHtml(totalCount)} 空闲
              </span>
            </div>
            <div class="server-ssh-line">
              <span>${escapeHtml(srv.username)}@${escapeHtml(srv.host)}:${escapeHtml(srv.port)}</span>
              <code class="ssh-code">${escapeHtml(sshCmd)}</code>
            </div>
          </div>

          <div class="server-actions">
            <button
              type="button"
              class="btn btn-secondary btn-xs"
              data-action="copy-ssh"
              data-server-id="${escapeHtml(srv.id)}"
            >
              📋 复制 SSH
            </button>
            <button
              type="button"
              class="btn btn-secondary btn-xs"
              data-action="edit-server"
              data-server-id="${escapeHtml(srv.id)}"
            >
              ✏️ 编辑
            </button>
            <button
              type="button"
              class="btn btn-secondary btn-xs"
              data-action="delete-server"
              data-server-id="${escapeHtml(srv.id)}"
            >
              🗑️ 删除
            </button>
          </div>
        </div>

        ${renderHostMetrics(srv.host_metrics)}
        ${errorBannerHtml}
        ${gpusHtml}
      </article>
    `;
  }

  function renderServerList() {
    const allServers = (state.statusData && state.statusData.servers) || [];
    renderGroupPills(allServers);

    const filtered = getFilteredServers(allServers);
    if (allServers.length === 0) {
      el.serverList.innerHTML = '';
      el.emptyState.hidden = false;
      el.emptyEmoji.textContent = '🐾';
      el.emptyTitle.textContent = '还没有添加 GPU 服务器';
      el.emptyDesc.textContent = '点击上方「➕ 添加服务器」，可直接粘贴 AutoDL SSH 命令一键解析并开始监控。';
      el.emptyAddServerBtn.hidden = false;
      el.emptyResetFilterBtn.hidden = true;
      return;
    }

    if (filtered.length === 0) {
      el.serverList.innerHTML = '';
      el.emptyState.hidden = false;
      el.emptyEmoji.textContent = '🔍';
      el.emptyTitle.textContent = '没有匹配筛选条件的服务器';
      el.emptyDesc.textContent = '试试切换分组、关闭“仅看有空闲卡”或清空搜索关键字。';
      el.emptyAddServerBtn.hidden = true;
      el.emptyResetFilterBtn.hidden = false;
      return;
    }

    el.emptyState.hidden = true;
    el.serverList.innerHTML = filtered.map(renderServerCard).join('');
  }

  // =========================================================================
  // Polling & Data Fetching (Sequential Non-Overlapping)
  // =========================================================================

  function clearPollTimer() {
    if (state.polling.timerId !== null) {
      clearTimeout(state.polling.timerId);
      state.polling.timerId = null;
    }
  }

  function scheduleNextPoll() {
    clearPollTimer();
    const sec = Number(state.settings.refresh_interval_sec ?? 10);
    if (state.polling.paused || !Number.isFinite(sec) || sec <= 0) {
      return;
    }
    state.polling.timerId = setTimeout(() => {
      refreshStatus(false);
    }, sec * 1000);
  }

  async function loadServersMeta() {
    try {
      const data = await apiJson('/api/servers');
      state.serversMeta = Array.isArray(data.servers) ? data.servers : [];
    } catch (_err) {
      // Non-fatal; fallback lookup handled on edit
    }
  }

  async function updateSettingsRemote(patch) {
    state.settingsMutationSeq += 1;
    state.settingsInFlight += 1;
    state.settingsLatestPutId += 1;
    const myPutId = state.settingsLatestPutId;
    try {
      const data = await apiJson('/api/settings', {
        method: 'PUT',
        body: JSON.stringify(patch),
      });
      if (myPutId === state.settingsLatestPutId && data && data.settings) {
        state.settings = { ...DEFAULT_SETTINGS, ...data.settings };
        renderSettingsControls();
      }
      return data;
    } finally {
      state.settingsInFlight = Math.max(0, state.settingsInFlight - 1);
      state.settingsMutationSeq += 1;
    }
  }

  async function loadInitialSettings() {
    const mySettingsSeq = state.settingsMutationSeq;
    try {
      const data = await apiJson('/api/settings');
      if (
        data &&
        data.settings &&
        state.settingsInFlight === 0 &&
        mySettingsSeq === state.settingsMutationSeq
      ) {
        state.settings = { ...DEFAULT_SETTINGS, ...data.settings };
        renderSettingsControls();
      }
    } catch (_err) {
      renderSettingsControls();
    }
  }

  async function refreshStatus(forceImmediate = false) {
    if (state.polling.isFetching) {
      if (forceImmediate) {
        state.polling.pendingRefresh = true;
      }
      return;
    }

    clearPollTimer();
    state.polling.isFetching = true;
    state.polling.pollSeq += 1;
    const mySeq = state.polling.pollSeq;
    const mySettingsSeq = state.settingsMutationSeq;
    renderPollingIndicator();

    try {
      const data = await apiJson('/api/status');
      if (mySeq !== state.polling.pollSeq) return;

      state.statusData = data;
      if (
        data.settings &&
        state.settingsInFlight === 0 &&
        mySettingsSeq === state.settingsMutationSeq
      ) {
        state.settings = { ...DEFAULT_SETTINGS, ...data.settings };
        renderSettingsControls();
      }

      renderSummaryAndMood(data);
      renderServerList();
      checkIdleTransitions(data.servers || []);
    } catch (err) {
      if (mySeq === state.polling.pollSeq) {
        showToast(`刷新失败：${err.message}`, 'error');
      }
    } finally {
      state.polling.isFetching = false;
      renderPollingIndicator();
      if (state.polling.pendingRefresh) {
        state.polling.pendingRefresh = false;
        refreshStatus(false);
      } else {
        scheduleNextPoll();
      }
    }
  }

  // =========================================================================
  // Modals: Add/Edit Server, Settings, Delete Confirm
  // =========================================================================

  function setAuthType(authType) {
    const next = authType === 'key' ? 'key' : 'password';
    state.modal.authType = next;
    el.authTabPassword.classList.toggle('is-active', next === 'password');
    el.authTabKey.classList.toggle('is-active', next === 'key');
    el.passwordAuthPanel.hidden = next !== 'password';
    el.keyAuthPanel.hidden = next !== 'key';
  }

  function resetServerModalButtons() {
    el.parseSshBtn.disabled = false;
    el.testConnBtn.disabled = false;
    el.testConnBtn.textContent = '🔌 测试连接';
    el.saveServerBtn.disabled = false;
  }

  function populateServerModalFields(src, meta) {
    el.srvNameInput.value = src.name || '';
    el.srvGroupInput.value = src.group || '默认分组';
    el.srvHostInput.value = src.host || '';
    el.srvPortInput.value = String(src.port != null ? src.port : 22);
    el.srvUsernameInput.value = src.username || '';
    el.srvKeyPathInput.value = src.key_path || '';

    const hasPwd = Boolean(meta && meta.has_password);
    const hasPassphrase = Boolean(meta && meta.has_key_passphrase);
    el.passwordHint.hidden = !hasPwd;
    el.passphraseHint.hidden = !hasPassphrase;
    el.srvPasswordInput.placeholder = hasPwd
      ? '已保存密码（留空保持不变）'
      : '请输入 SSH 登录密码（本地明文保存在 servers.json）';
    el.srvKeyPassphraseInput.placeholder = hasPassphrase
      ? '已保存私钥密码（留空保持不变）'
      : '如私钥无密码可留空';

    setAuthType(src.auth_type || 'password');
  }

  async function openServerModal(serverId = null) {
    state.modal.sessionSeq += 1;
    const mySession = state.modal.sessionSeq;

    resetServerModalButtons();
    setInlineFeedback(el.parseSshFeedback, '', '');
    setInlineFeedback(el.serverFormError, '', '');
    setInlineFeedback(el.testConnResult, '', '');
    el.sshPasteInput.value = '';
    el.srvPasswordInput.value = '';
    el.srvPasswordInput.type = 'password';
    el.srvKeyPassphraseInput.value = '';

    if (!serverId) {
      state.modal.editingServerId = null;
      el.serverModalTitle.textContent = '添加服务器';
      el.srvNameInput.value = '';
      el.srvGroupInput.value = '';
      el.srvHostInput.value = '';
      el.srvPortInput.value = '22';
      el.srvUsernameInput.value = 'root';
      el.srvKeyPathInput.value = '';
      el.srvPasswordInput.placeholder = '请输入 SSH 登录密码（本地明文保存在 servers.json）';
      el.srvKeyPassphraseInput.placeholder = '如私钥无密码可留空';
      el.passwordHint.hidden = true;
      el.passphraseHint.hidden = true;
      setAuthType('password');
      el.serverModal.hidden = false;
      el.sshPasteInput.focus();
      return;
    }

    state.modal.editingServerId = serverId;
    el.serverModalTitle.textContent = '编辑服务器';

    const statusSrv =
      state.statusData && Array.isArray(state.statusData.servers)
        ? state.statusData.servers.find((s) => s.id === serverId)
        : null;
    let meta = state.serversMeta.find((s) => s.id === serverId);
    populateServerModalFields(meta || statusSrv || {}, meta);
    el.serverModal.hidden = false;

    if (!meta) {
      await loadServersMeta();
      if (mySession !== state.modal.sessionSeq || el.serverModal.hidden) return;
      meta = state.serversMeta.find((s) => s.id === serverId);
      populateServerModalFields(meta || statusSrv || {}, meta);
    }

    el.srvNameInput.focus();
  }

  function closeServerModal() {
    state.modal.sessionSeq += 1;
    el.serverModal.hidden = true;
    state.modal.editingServerId = null;
    resetServerModalButtons();
  }

  function buildValidatedServerPayload(isEdit, forTest = false) {
    const name = el.srvNameInput.value.trim();
    const group = el.srvGroupInput.value.trim() || '默认分组';
    const host = el.srvHostInput.value.trim();
    const portRaw = el.srvPortInput.value.trim();
    const username = el.srvUsernameInput.value.trim();
    const authType = state.modal.authType;
    const password = el.srvPasswordInput.value;
    const keyPath = el.srvKeyPathInput.value.trim();
    const keyPassphrase = el.srvKeyPassphraseInput.value;

    if (!forTest && !name) {
      throw new Error('请填写服务器名称');
    }
    if (!host || /\s/.test(host)) {
      throw new Error('请填写合法的主机地址（不能包含空格）');
    }
    if (
      (el.srvPortInput.validity && el.srvPortInput.validity.badInput) ||
      portRaw === '' ||
      !/^\d+$/.test(portRaw)
    ) {
      throw new Error('SSH 端口必须为 1–65535 之间的整数');
    }
    const port = Number(portRaw);
    if (!Number.isInteger(port) || port < 1 || port > 65535) {
      throw new Error('SSH 端口必须为 1–65535 之间的整数');
    }
    if (!username || /\s/.test(username)) {
      throw new Error('请填写合法的用户名（不能包含空格）');
    }
    if (authType === 'key' && !keyPath) {
      throw new Error('使用私钥认证时必须填写私钥文件路径');
    }

    const payload = {
      name: name || host,
      group,
      host,
      port,
      username,
      auth_type: authType,
      key_path: keyPath,
    };

    if (isEdit) {
      if (password !== '') {
        payload.password = password;
      }
      if (keyPassphrase !== '') {
        payload.key_passphrase = keyPassphrase;
      }
    } else {
      payload.password = password;
      payload.key_passphrase = keyPassphrase;
    }

    return payload;
  }

  async function handleParseSshClick() {
    const command = el.sshPasteInput.value.trim();
    if (!command) {
      setInlineFeedback(el.parseSshFeedback, 'error', '请先粘贴需要解析的 SSH 命令');
      return;
    }
    const mySession = state.modal.sessionSeq;
    try {
      el.parseSshBtn.disabled = true;
      const data = await apiJson('/api/parse-ssh', {
        method: 'POST',
        body: JSON.stringify({ command }),
      });
      if (mySession !== state.modal.sessionSeq || el.serverModal.hidden) return;
      const parsed = data.parsed;
      el.srvHostInput.value = parsed.host;
      el.srvPortInput.value = String(parsed.port);
      el.srvUsernameInput.value = parsed.username;
      if (!el.srvGroupInput.value.trim() && /seetacloud|autodl/i.test(parsed.host)) {
        el.srvGroupInput.value = '☁️ AutoDL';
      }
      if (!el.srvNameInput.value.trim()) {
        el.srvNameInput.value = /seetacloud|autodl/i.test(parsed.host)
          ? `AutoDL (${parsed.host})`
          : parsed.host;
      }
      setInlineFeedback(
        el.parseSshFeedback,
        'success',
        `解析成功：${parsed.username}@${parsed.host}:${parsed.port}`
      );
    } catch (err) {
      if (mySession !== state.modal.sessionSeq || el.serverModal.hidden) return;
      setInlineFeedback(el.parseSshFeedback, 'error', err.message || 'SSH 命令解析失败');
    } finally {
      if (mySession === state.modal.sessionSeq) {
        el.parseSshBtn.disabled = false;
      }
    }
  }

  async function handleTestConnection() {
    setInlineFeedback(el.serverFormError, '', '');
    setInlineFeedback(el.testConnResult, '', '');

    let payload;
    try {
      const isEdit = Boolean(state.modal.editingServerId);
      payload = buildValidatedServerPayload(isEdit, true);
      if (isEdit) {
        payload.id = state.modal.editingServerId;
      }
    } catch (err) {
      setInlineFeedback(el.serverFormError, 'error', err.message);
      return;
    }

    const mySession = state.modal.sessionSeq;
    try {
      el.testConnBtn.disabled = true;
      el.testConnBtn.textContent = '⏳ 正在测试...';
      const data = await apiJson('/api/servers/test', {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (mySession !== state.modal.sessionSeq || el.serverModal.hidden) return;
      const res = data.result || {};
      if (res.online && !res.error) {
        const latNum = toFiniteNumber(res.latency_ms);
        const lat = latNum !== null ? `${formatNumber(latNum, 1)} ms` : '—';
        const gpuCount = toFiniteNumber(res.gpu_count) ?? 0;
        setInlineFeedback(
          el.testConnResult,
          'success',
          `✅ 连接成功 · 延迟 ${lat} · 检测到 ${gpuCount} 张 GPU`
        );
      } else if (res.online && res.error) {
        setInlineFeedback(
          el.testConnResult,
          'warn',
          `⚠️ SSH 已连通，但采集异常：${res.error}`
        );
      } else {
        setInlineFeedback(
          el.testConnResult,
          'error',
          `❌ 连接失败：${res.error || '无法连接目标服务器'}`
        );
      }
    } catch (err) {
      if (mySession !== state.modal.sessionSeq || el.serverModal.hidden) return;
      setInlineFeedback(el.testConnResult, 'error', `❌ 测试请求失败：${err.message}`);
    } finally {
      if (mySession === state.modal.sessionSeq) {
        el.testConnBtn.disabled = false;
        el.testConnBtn.textContent = '🔌 测试连接';
      }
    }
  }

  async function handleSaveServer(evt) {
    evt.preventDefault();
    setInlineFeedback(el.serverFormError, '', '');

    const isEdit = Boolean(state.modal.editingServerId);
    const targetId = state.modal.editingServerId;
    let payload;
    try {
      payload = buildValidatedServerPayload(isEdit, false);
    } catch (err) {
      setInlineFeedback(el.serverFormError, 'error', err.message);
      return;
    }

    const mySession = state.modal.sessionSeq;
    let saved = false;
    try {
      el.saveServerBtn.disabled = true;
      if (isEdit) {
        await apiJson(`/api/servers/${encodeURIComponent(targetId)}`, {
          method: 'PUT',
          body: JSON.stringify(payload),
        });
        showToast('服务器配置已更新', 'success');
      } else {
        await apiJson('/api/servers', {
          method: 'POST',
          body: JSON.stringify(payload),
        });
        showToast('服务器添加成功', 'success');
      }
      if (mySession === state.modal.sessionSeq) {
        closeServerModal();
      }
      saved = true;
    } catch (err) {
      if (mySession === state.modal.sessionSeq && !el.serverModal.hidden) {
        setInlineFeedback(el.serverFormError, 'error', err.message || '保存失败');
      }
    } finally {
      if (mySession === state.modal.sessionSeq) {
        el.saveServerBtn.disabled = false;
      }
    }
    if (saved) {
      await loadServersMeta();
      await refreshStatus(true);
    }
  }

  // Settings Modal
  function openSettingsModal() {
    el.saveSettingsBtn.disabled = false;
    setInlineFeedback(el.settingsFormError, '', '');
    el.idleVramInput.value = String(state.settings.idle_vram_percent ?? 10);
    el.idleUtilInput.value = String(state.settings.idle_util_percent ?? 10);
    el.busyThresholdInput.value = String(state.settings.busy_threshold_percent ?? 80);
    el.highTempInput.value = String(state.settings.high_temp_c ?? 80);
    el.settingsModal.hidden = false;
    el.idleVramInput.focus();
  }

  function closeSettingsModal() {
    el.settingsModal.hidden = true;
    el.saveSettingsBtn.disabled = false;
  }

  async function handleSaveSettings(evt) {
    evt.preventDefault();
    setInlineFeedback(el.settingsFormError, '', '');

    const readNumericSetting = (inputEl) => {
      if (!inputEl || (inputEl.validity && inputEl.validity.badInput)) {
        return NaN;
      }
      const raw = inputEl.value.trim();
      if (raw === '') {
        return NaN;
      }
      const num = Number(raw);
      return Number.isFinite(num) ? num : NaN;
    };

    const idleVram = readNumericSetting(el.idleVramInput);
    const idleUtil = readNumericSetting(el.idleUtilInput);
    const busyThreshold = readNumericSetting(el.busyThresholdInput);
    const highTemp = readNumericSetting(el.highTempInput);

    const isPct = (v) => Number.isFinite(v) && v >= 0 && v <= 100;
    if (!isPct(idleVram) || !isPct(idleUtil) || !isPct(busyThreshold)) {
      setInlineFeedback(el.settingsFormError, 'error', '百分比阈值必须在 0 到 100 之间');
      return;
    }
    if (!Number.isFinite(highTemp) || highTemp < 0 || highTemp > 150) {
      setInlineFeedback(el.settingsFormError, 'error', '高温预警阈值必须在 0 到 150 °C 之间');
      return;
    }

    let saved = false;
    try {
      el.saveSettingsBtn.disabled = true;
      await updateSettingsRemote({
        idle_vram_percent: idleVram,
        idle_util_percent: idleUtil,
        busy_threshold_percent: busyThreshold,
        high_temp_c: highTemp,
      });
      closeSettingsModal();
      showToast('监控阈值已保存', 'success');
      saved = true;
    } catch (err) {
      setInlineFeedback(el.settingsFormError, 'error', err.message || '保存设置失败');
    } finally {
      el.saveSettingsBtn.disabled = false;
    }
    if (saved) {
      await refreshStatus(true);
    }
  }

  // Delete Confirm Modal
  function openDeleteModal(serverId) {
    const allServers = (state.statusData && state.statusData.servers) || state.serversMeta || [];
    const target = allServers.find((s) => s.id === serverId);
    state.modal.deletingServerId = serverId;
    el.confirmDeleteBtn.disabled = false;
    el.deleteServerName.textContent = target ? target.name || target.host : serverId;
    setInlineFeedback(el.deleteModalError, '', '');
    el.deleteModal.hidden = false;
    el.confirmDeleteBtn.focus();
  }

  function closeDeleteModal() {
    el.deleteModal.hidden = true;
    state.modal.deletingServerId = null;
    el.confirmDeleteBtn.disabled = false;
  }

  async function handleConfirmDelete() {
    const id = state.modal.deletingServerId;
    if (!id) return;
    let deleted = false;
    try {
      el.confirmDeleteBtn.disabled = true;
      await apiJson(`/api/servers/${encodeURIComponent(id)}`, {
        method: 'DELETE',
      });
      closeDeleteModal();
      showToast('服务器已删除', 'success');
      deleted = true;
    } catch (err) {
      setInlineFeedback(el.deleteModalError, 'error', err.message || '删除失败');
    } finally {
      el.confirmDeleteBtn.disabled = false;
    }
    if (deleted) {
      await loadServersMeta();
      await refreshStatus(true);
    }
  }

  // =========================================================================
  // SSH Config Import Modal
  // =========================================================================

  let sshImportCandidates = [];

  function closeSshImportModal() {
    if (!el.sshImportModal) return;
    el.sshImportModal.hidden = true;
    setInlineFeedback(el.sshImportError, '', '');
  }

  function renderSshImportList(scanData) {
    if (!el.sshImportList) return;
    sshImportCandidates = Array.isArray(scanData.hosts) ? scanData.hosts : [];

    if (!scanData.exists) {
      el.sshImportPathHint.textContent = `未找到配置文件：${scanData.path || '~/.ssh/config'}`;
      el.sshImportList.innerHTML =
        '<div class="ssh-import-empty">当前电脑还没有检测到 ~/.ssh/config 文件，你可以直接点击「添加服务器」手动添加。</div>';
      el.confirmSshImportBtn.disabled = true;
      return;
    }

    el.sshImportPathHint.textContent = `已读取：${scanData.path}（共识别 ${sshImportCandidates.length} 条主机配置）`;

    if (sshImportCandidates.length === 0) {
      el.sshImportList.innerHTML =
        '<div class="ssh-import-empty">~/.ssh/config 中暂未解析到可导入的远程主机配置。</div>';
      el.confirmSshImportBtn.disabled = true;
      return;
    }

    el.confirmSshImportBtn.disabled = false;
    el.sshImportList.innerHTML = sshImportCandidates
      .map((item, idx) => {
        const isExisting = Boolean(item.already_exists);
        const isGit = Boolean(item.is_git_host);
        const checked = !isExisting && !isGit ? 'checked' : '';
        const disabled = isExisting ? 'disabled' : '';
        const badges = [];
        if (isExisting) badges.push('<span class="ssh-import-badge is-added">已导入</span>');
        if (isGit) badges.push('<span class="ssh-import-badge is-git">Git 主机</span>');
        badges.push(
          `<span class="ssh-import-badge">${item.auth_type === 'key' ? '🔑 密钥认证' : '🔒 密码认证'}</span>`
        );
        const keyInfo = item.key_path
          ? `<div class="ssh-import-key">私钥：${escapeHtml(item.key_path)}</div>`
          : '';
        return `
          <label class="ssh-import-item ${isExisting ? 'is-existing' : ''}">
            <input type="checkbox" data-ssh-idx="${idx}" ${checked} ${disabled} />
            <div class="ssh-import-meta">
              <div class="ssh-import-top">
                <span class="ssh-import-name">${escapeHtml(item.name)}</span>
                ${badges.join('')}
              </div>
              <div class="ssh-import-endpoint">${escapeHtml(item.username)}@${escapeHtml(item.host)}:${escapeHtml(String(item.port))}</div>
              ${keyInfo}
            </div>
          </label>
        `;
      })
      .join('');
  }

  async function scanLocalSshConfig() {
    if (!el.sshImportModal) return;
    setInlineFeedback(el.sshImportError, '', '');
    el.sshImportPathHint.textContent = '正在扫描本机 ~/.ssh/config ...';
    el.sshImportList.innerHTML = '<div class="ssh-import-empty">正在读取本机 SSH 配置...</div>';
    el.confirmSshImportBtn.disabled = true;
    try {
      const data = await apiRequest('/api/ssh-config/scan');
      renderSshImportList(data);
    } catch (err) {
      el.sshImportPathHint.textContent = '扫描失败';
      el.sshImportList.innerHTML = '';
      setInlineFeedback(el.sshImportError, 'error', err.message || '读取 ~/.ssh/config 失败');
    }
  }

  async function openSshImportModal() {
    if (!el.sshImportModal) return;
    el.sshImportModal.hidden = false;
    await scanLocalSshConfig();
  }

  async function submitSshImport() {
    if (!el.sshImportList) return;
    const boxes = Array.from(el.sshImportList.querySelectorAll('input[type="checkbox"][data-ssh-idx]:checked'));
    const selected = boxes
      .map((box) => sshImportCandidates[Number(box.getAttribute('data-ssh-idx'))])
      .filter(Boolean);

    if (selected.length === 0) {
      setInlineFeedback(el.sshImportError, 'error', '请至少勾选 1 台尚未导入的服务器');
      return;
    }

    setInlineFeedback(el.sshImportError, '', '');
    el.confirmSshImportBtn.disabled = true;
    let importedCount = 0;
    try {
      const data = await apiRequest('/api/ssh-config/import', {
        method: 'POST',
        body: JSON.stringify({ hosts: selected }),
      });
      importedCount = Number(data.imported_count || 0);
      closeSshImportModal();
      showToast(
        importedCount > 0 ? `已成功导入 ${importedCount} 台 SSH 服务器` : '所选服务器均已存在，未重复导入',
        importedCount > 0 ? 'success' : 'info'
      );
    } catch (err) {
      setInlineFeedback(el.sshImportError, 'error', err.message || '导入失败');
    } finally {
      el.confirmSshImportBtn.disabled = false;
    }
    if (importedCount > 0) {
      await loadServersMeta();
      await refreshStatus(true);
    }
  }

  // =========================================================================
  // Event Wiring
  // =========================================================================

  function bindEvents() {
    // Navbar actions
    el.openAddServerBtn.addEventListener('click', () => openServerModal(null));
    el.emptyAddServerBtn.addEventListener('click', () => openServerModal(null));
    el.openSettingsBtn.addEventListener('click', openSettingsModal);
    if (el.openSshImportBtn) {
      el.openSshImportBtn.addEventListener('click', openSshImportModal);
    }
    if (el.closeSshImportModalBtn) {
      el.closeSshImportModalBtn.addEventListener('click', closeSshImportModal);
    }
    if (el.cancelSshImportBtn) {
      el.cancelSshImportBtn.addEventListener('click', closeSshImportModal);
    }
    if (el.rescanSshConfigBtn) {
      el.rescanSshConfigBtn.addEventListener('click', scanLocalSshConfig);
    }
    if (el.confirmSshImportBtn) {
      el.confirmSshImportBtn.addEventListener('click', submitSshImport);
    }
    if (el.sshImportModal) {
      el.sshImportModal.addEventListener('click', (evt) => {
        if (evt.target === el.sshImportModal) closeSshImportModal();
      });
    }

    el.toggleNotifyBtn.addEventListener('click', async () => {
      const nextVal = !state.settings.notify_on_idle;
      if (nextVal && typeof Notification !== 'undefined' && Notification.permission === 'default') {
        try {
          const permResult = Notification.requestPermission();
          if (permResult && typeof permResult.then === 'function') {
            permResult.catch(() => {});
          }
        } catch (_err) {
          // Safe fallback in headless browsers
        }
      }
      try {
        await updateSettingsRemote({ notify_on_idle: nextVal });
        if (nextVal && typeof Notification !== 'undefined' && Notification.permission === 'denied') {
          showToast('已开启空闲通知（当前浏览器禁止桌面弹窗，请在浏览器设置中允许通知）');
        } else {
          showToast(nextVal ? '已开启空闲 GPU 桌面通知' : '已关闭空闲 GPU 桌面通知', 'success');
        }
      } catch (err) {
        showToast(`更新通知设置失败：${err.message}`, 'error');
      }
    });

    el.toggleSoundBtn.addEventListener('click', async () => {
      const nextVal = !state.settings.sound_on_idle;
      if (nextVal) {
        playSoftChime();
      }
      try {
        await updateSettingsRemote({ sound_on_idle: nextVal });
        showToast(nextVal ? '已开启空闲 GPU 提示音' : '已关闭空闲 GPU 提示音', 'success');
      } catch (err) {
        showToast(`更新提示音设置失败：${err.message}`, 'error');
      }
    });

    // Filters
    el.groupPills.addEventListener('click', (evt) => {
      const btn = evt.target.closest('[data-group]');
      if (!btn) return;
      state.filters.group = btn.getAttribute('data-group') || 'all';
      renderServerList();
    });

    el.filterAllBtn.addEventListener('click', () => {
      state.filters.onlyIdle = false;
      el.filterAllBtn.classList.add('is-active');
      el.filterIdleBtn.classList.remove('is-active');
      renderServerList();
    });

    el.filterIdleBtn.addEventListener('click', () => {
      state.filters.onlyIdle = true;
      el.filterIdleBtn.classList.add('is-active');
      el.filterAllBtn.classList.remove('is-active');
      renderServerList();
    });

    el.searchInput.addEventListener('input', () => {
      state.filters.search = el.searchInput.value;
      el.clearSearchBtn.hidden = !state.filters.search;
      renderServerList();
    });

    el.clearSearchBtn.addEventListener('click', () => {
      el.searchInput.value = '';
      state.filters.search = '';
      el.clearSearchBtn.hidden = true;
      renderServerList();
      el.searchInput.focus();
    });

    el.emptyResetFilterBtn.addEventListener('click', () => {
      state.filters.group = 'all';
      state.filters.onlyIdle = false;
      state.filters.search = '';
      el.searchInput.value = '';
      el.clearSearchBtn.hidden = true;
      el.filterAllBtn.classList.add('is-active');
      el.filterIdleBtn.classList.remove('is-active');
      renderServerList();
    });

    // Refresh Controls
    el.refreshIntervalSelect.addEventListener('change', async () => {
      const sec = parseInt(el.refreshIntervalSelect.value, 10);
      if (!Number.isInteger(sec) || sec < 0 || sec > 3600) return;
      try {
        await updateSettingsRemote({ refresh_interval_sec: sec });
        scheduleNextPoll();
        showToast(sec === 0 ? '已切换为手动刷新' : `刷新频率已设为 ${sec} 秒`, 'success');
      } catch (err) {
        renderSettingsControls();
        showToast(`保存刷新频率失败：${err.message}`, 'error');
      }
    });

    el.pauseRefreshBtn.addEventListener('click', () => {
      state.polling.paused = !state.polling.paused;
      renderPollingIndicator();
      if (state.polling.paused) {
        clearPollTimer();
      } else {
        scheduleNextPoll();
      }
    });

    el.refreshNowBtn.addEventListener('click', () => {
      refreshStatus(true);
    });

    // Delegated Server Card Actions
    el.serverList.addEventListener('click', async (evt) => {
      const btn = evt.target.closest('[data-action]');
      if (!btn) return;
      const action = btn.getAttribute('data-action');
      const serverId = btn.getAttribute('data-server-id');
      if (!serverId) return;

      if (action === 'copy-ssh') {
        const allServers = (state.statusData && state.statusData.servers) || [];
        const srv = allServers.find((s) => s.id === serverId);
        if (!srv) return;
        const sshCmd =
          srv.ssh_command ||
          (Number(srv.port) === 22
            ? `ssh ${srv.username}@${srv.host}`
            : `ssh -p ${srv.port} ${srv.username}@${srv.host}`);
        const ok = await copyToClipboard(sshCmd);
        showToast(ok ? `已复制 SSH 命令：${sshCmd}` : `复制失败，请手动复制：${sshCmd}`, ok ? 'success' : 'error');
      } else if (action === 'edit-server') {
        openServerModal(serverId);
      } else if (action === 'delete-server') {
        openDeleteModal(serverId);
      }
    });

    // Server Modal Events
    el.closeServerModalBtn.addEventListener('click', closeServerModal);
    el.cancelServerBtn.addEventListener('click', closeServerModal);
    el.serverModal.addEventListener('click', (evt) => {
      if (evt.target === el.serverModal) closeServerModal();
    });

    el.sshPasteInput.addEventListener('input', () => {
      const quick = quickParseSsh(el.sshPasteInput.value);
      if (quick) {
        el.srvHostInput.value = quick.host;
        el.srvPortInput.value = String(quick.port);
        el.srvUsernameInput.value = quick.username;
        if (!el.srvGroupInput.value.trim() && /seetacloud|autodl/i.test(quick.host)) {
          el.srvGroupInput.value = '☁️ AutoDL';
        }
        setInlineFeedback(
          el.parseSshFeedback,
          'success',
          `已自动识别：${quick.username}@${quick.host}:${quick.port}`
        );
      } else {
        setInlineFeedback(el.parseSshFeedback, '', '');
      }
    });

    el.parseSshBtn.addEventListener('click', handleParseSshClick);
    el.authTabPassword.addEventListener('click', () => setAuthType('password'));
    el.authTabKey.addEventListener('click', () => setAuthType('key'));
    el.togglePwdVisBtn.addEventListener('click', () => {
      el.srvPasswordInput.type = el.srvPasswordInput.type === 'password' ? 'text' : 'password';
    });
    el.testConnBtn.addEventListener('click', handleTestConnection);
    el.serverForm.addEventListener('submit', handleSaveServer);

    // Settings Modal Events
    el.closeSettingsModalBtn.addEventListener('click', closeSettingsModal);
    el.cancelSettingsBtn.addEventListener('click', closeSettingsModal);
    el.settingsModal.addEventListener('click', (evt) => {
      if (evt.target === el.settingsModal) closeSettingsModal();
    });
    el.resetSettingsDefaultBtn.addEventListener('click', () => {
      el.idleVramInput.value = String(DEFAULT_SETTINGS.idle_vram_percent);
      el.idleUtilInput.value = String(DEFAULT_SETTINGS.idle_util_percent);
      el.busyThresholdInput.value = String(DEFAULT_SETTINGS.busy_threshold_percent);
      el.highTempInput.value = String(DEFAULT_SETTINGS.high_temp_c);
      setInlineFeedback(el.settingsFormError, '', '');
    });
    el.settingsForm.addEventListener('submit', handleSaveSettings);

    // Delete Modal Events
    el.closeDeleteModalBtn.addEventListener('click', closeDeleteModal);
    el.cancelDeleteBtn.addEventListener('click', closeDeleteModal);
    el.deleteModal.addEventListener('click', (evt) => {
      if (evt.target === el.deleteModal) closeDeleteModal();
    });
    el.confirmDeleteBtn.addEventListener('click', handleConfirmDelete);

    // Global Escape Key for Modals
    document.addEventListener('keydown', (evt) => {
      if (evt.key !== 'Escape') return;
      if (!el.deleteModal.hidden) closeDeleteModal();
      else if (!el.settingsModal.hidden) closeSettingsModal();
      else if (!el.serverModal.hidden) closeServerModal();
    });
  }

  // =========================================================================
  // Bootstrap
  // =========================================================================

  async function init() {
    bindEvents();
    await Promise.all([loadInitialSettings(), loadServersMeta()]);
    await refreshStatus(false);
  }

  document.addEventListener('DOMContentLoaded', init);
})();
