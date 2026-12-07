(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const terminal = new Set([
    'completed',
    'failed',
    'cancelled',
    'budget_exhausted',
    'interrupted',
    'unresolved',
  ]);
  const EVENT_PAGE_SIZE = 200;
  const LEASE_INTERVAL_MS = 20000;
  const LEASE_VISIBILITY_COOLDOWN_MS = 10000;
  const POLL_INTERVAL_MS = 2500;
  const POLL_MAX_BACKOFF_MS = 20000;
  const MIN_HYPOTHESIS_LEN = 16;

  let csrf = '';
  let active = '';
  let after = 0;
  let boot = {};
  let busy = false;
  let cancelling = false;
  let loadedArtifactsId = '';
  let activeTerminalDrained = false;
  let lastActiveStatus = '';
  let lastHistorySig = '';
  let refreshGen = 0;
  let refreshInFlight = false;
  let refreshAbort = null;
  let outputsAbort = null;
  let pollTimer = null;
  let pollRunning = false;
  let pollConsecutiveErrors = 0;

  const leaseId = createLeaseId();
  let leaseTimer = null;
  let leasePermanent = false;
  let leaseLeaving = false;
  let leaseInFlight = false;
  let leaseAbort = null;
  let lastLeaseBeatAt = 0;

  function createLeaseId() {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
      return crypto.randomUUID();
    }
    const bytes = new Uint8Array(16);
    if (typeof crypto !== 'undefined' && typeof crypto.getRandomValues === 'function') {
      crypto.getRandomValues(bytes);
    } else {
      for (let i = 0; i < bytes.length; i += 1) {
        bytes[i] = Math.floor(Math.random() * 256);
      }
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
    return (
      hex.slice(0, 8) +
      '-' +
      hex.slice(8, 12) +
      '-' +
      hex.slice(12, 16) +
      '-' +
      hex.slice(16, 20) +
      '-' +
      hex.slice(20)
    );
  }

  function notice(text) {
    const el = $('notice');
    if (!el) return;
    el.textContent = text || '';
    el.hidden = !text;
  }

  function formatFastApiDetail(detail) {
    if (typeof detail === 'string') return detail;
    if (!Array.isArray(detail)) return '';
    return detail
      .map((item) => {
        if (typeof item === 'string') return item;
        if (!item || typeof item !== 'object') return '';
        const field = Array.isArray(item.loc) ? item.loc.slice(1).join('.') : '';
        const msg = typeof item.msg === 'string' ? item.msg : '';
        return field && msg ? field + ': ' + msg : msg || field;
      })
      .filter(Boolean)
      .join('; ');
  }

  function extractErrorMessage(data, status) {
    if (data && typeof data === 'object') {
      const detail = formatFastApiDetail(data.detail);
      if (detail) return detail;
      if (typeof data.error === 'string' && data.error) return data.error;
      if (typeof data.message === 'string' && data.message) return data.message;
    }
    if (status) return 'Request failed (HTTP ' + status + '). Please try again.';
    return 'Request failed. Please try again.';
  }

  async function readJsonSafe(response) {
    const raw = await response.text();
    if (!raw || !raw.trim()) return null;
    try {
      return JSON.parse(raw);
    } catch {
      return null;
    }
  }

  async function resyncCsrf(signal, allowNewSession) {
    csrf = '';
    const meResp = await fetch('/api/me', { credentials: 'same-origin', signal });
    if (meResp.ok) {
      const meData = await readJsonSafe(meResp);
      if (meData && typeof meData.csrf_token === 'string' && meData.csrf_token) {
        csrf = meData.csrf_token;
        startLeaseHeartbeat();
        return true;
      }
    }
    if (!allowNewSession) return false;
    const invitationEl = $('invitation');
    const sessResp = await fetch('/api/session', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ invitation: invitationEl ? invitationEl.value : '' }),
      signal,
    });
    if (!sessResp.ok) return false;
    const sessData = await readJsonSafe(sessResp);
    if (sessData && typeof sessData.csrf_token === 'string' && sessData.csrf_token) {
      csrf = sessData.csrf_token;
      leasePermanent = false;
      startLeaseHeartbeat();
      return true;
    }
    return false;
  }

  async function api(path, body, opts) {
    const options = opts || {};
    const fetchOpts = {
      credentials: 'same-origin',
      headers: {},
      signal: options.signal,
    };
    const isPost = body !== undefined;
    if (isPost) {
      fetchOpts.method = 'POST';
      fetchOpts.headers = { 'Content-Type': 'application/json' };
      if (csrf) fetchOpts.headers['X-CSRF-Token'] = csrf;
      fetchOpts.body = JSON.stringify(body);
    }
    const response = await fetch(path, fetchOpts);
    if (
      isPost &&
      !options.retried &&
      path !== '/api/session' &&
      (response.status === 401 || response.status === 403)
    ) {
      const refreshed = await resyncCsrf(options.signal, Boolean(options.allowNewSession));
      if (refreshed) {
        return api(path, body, { ...options, retried: true });
      }
    }
    const data = await readJsonSafe(response);
    if (!response.ok) {
      const err = new Error(extractErrorMessage(data, response.status));
      err.status = response.status;
      throw err;
    }
    if (data === null) {
      const err = new Error('Unexpected response from server. Please try again.');
      err.status = response.status;
      throw err;
    }
    return data;
  }

  function stopLeaseHeartbeat() {
    if (leaseTimer !== null) {
      clearInterval(leaseTimer);
      leaseTimer = null;
    }
    if (leaseAbort) {
      leaseAbort.abort();
      leaseAbort = null;
    }
  }

  async function sendHeartbeat(opts) {
    const fromVisibility = Boolean(opts && opts.fromVisibility);
    if (!csrf || leasePermanent || leaseLeaving || leaseInFlight || document.hidden) return;
    if (
      fromVisibility &&
      lastLeaseBeatAt > 0 &&
      Date.now() - lastLeaseBeatAt < LEASE_VISIBILITY_COOLDOWN_MS
    ) {
      return;
    }
    leaseInFlight = true;
    leaseAbort = new AbortController();
    const signal = leaseAbort.signal;
    try {
      const result = await api(
        '/api/session/heartbeat',
        { lease: leaseId },
        { signal, allowNewSession: false },
      );
      if (leaseLeaving) return;
      lastLeaseBeatAt = Date.now();
      if (result && result.temporary === false) {
        leasePermanent = true;
        stopLeaseHeartbeat();
      }
    } catch (err) {
      if (err && (err.status === 401 || err.status === 403)) {
        stopLeaseHeartbeat();
      }
    } finally {
      leaseInFlight = false;
      if (leaseAbort && leaseAbort.signal === signal) {
        leaseAbort = null;
      }
    }
  }

  function startLeaseHeartbeat() {
    if (!csrf || leasePermanent) return;
    if (leaseTimer === null) {
      leaseTimer = setInterval(sendHeartbeat, LEASE_INTERVAL_MS);
    }
    if (!document.hidden) {
      sendHeartbeat();
    }
  }

  async function session() {
    if (csrf) {
      startLeaseHeartbeat();
      return;
    }
    const invitationEl = $('invitation');
    const data = await api('/api/session', {
      invitation: invitationEl ? invitationEl.value : '',
    });
    csrf = data.csrf_token || '';
    leasePermanent = false;
    startLeaseHeartbeat();
  }

  function time(seconds) {
    const safe = Math.max(0, Number(seconds) || 0);
    return Math.floor(safe / 60) + 'm ' + Math.floor(safe % 60) + 's';
  }

  function jobModeLabel(mode) {
    if (mode === 'reproduce') return 'Numerical demo';
    if (mode === 'interactive') return 'Workspace turn';
    return 'AI investigation';
  }

  function buttons() {
    $('research').disabled = busy || !boot.research_ready;
    $('reproduce').disabled = busy;
  }

  const eventNames = {
    queued: 'Queued',
    running: 'Running',
    started: 'Run started',
    thinking: 'Model working',
    usage: 'Model usage',
    provider_wait: 'Waiting to retry model',
    brief_prepared: 'Study brief prepared',
    experiment_started: 'Simulation started',
    experiment_finished: 'Simulation completed',
    experiment_failed: 'Simulation failed',
    review: 'Independent review',
    review_incomplete: 'Review incomplete',
    completed: 'Investigation finished',
    failed: 'Failed',
    provider_error: 'Model connection error',
    budget_exhausted: 'Time limit reached',
    cancel_requested: 'Stop requested',
    cancelled: 'Stopped',
    error: 'Run error',
    interrupted: 'Interrupted',
    unresolved: 'Claim unresolved',
  };

  function formatEventDetail(row) {
    if (!row || typeof row !== 'object') return '';
    if (row.kind === 'experiment_started') {
      if (row.parameters && typeof row.parameters === 'object') {
        const cells = row.parameters.grid_cells || 64;
        return 'Matched-moment PIC pair · ' + cells + ' cells';
      }
      if (row.tool) return 'Native simulation · ' + String(row.tool);
      if (row.message) return String(row.message);
      return row.experiment ? 'Experiment ' + String(row.experiment).slice(0, 16) : '';
    }
    if (row.kind === 'experiment_finished') {
      if (Array.isArray(row.cases) && row.cases.length) {
        return row.cases
          .map((c) => {
            const dist = String(c?.distribution ?? 'case').replaceAll('_', ' ');
            const cls = String(c?.classification ?? 'recorded');
            return dist + ': ' + cls;
          })
          .join(' · ');
      }
      const parts = [];
      if (row.tool) parts.push(String(row.tool));
      if (row.status) parts.push(String(row.status).replaceAll('_', ' '));
      if (row.experiment) parts.push(String(row.experiment).slice(0, 16));
      return parts.length ? parts.join(' · ') : String(row.message || '');
    }
    if (row.kind === 'thinking') {
      return [row.role, row.model].filter(Boolean).join(' · ');
    }
    if (row.kind === 'usage') {
      const inputTokens = Number(row.input_tokens);
      const outputTokens = Number(row.output_tokens);
      const inLabel = Number.isFinite(inputTokens) ? inputTokens.toLocaleString() : '0';
      const outLabel = Number.isFinite(outputTokens) ? outputTokens.toLocaleString() : '0';
      return inLabel + ' input / ' + outLabel + ' output tokens';
    }
    if (row.kind === 'review') {
      if (row.verdict && typeof row.verdict === 'object') {
        const head = [row.verdict.decision, row.verdict.disposition].filter(Boolean).join(' · ');
        const rationale = row.verdict.rationale ? String(row.verdict.rationale) : '';
        if (head && rationale) return head + '\n' + rationale;
        return head || rationale || String(row.message || '');
      }
      return String(row.message || '');
    }
    return row.message ? String(row.message) : '';
  }

  function buildEventNode(row) {
    const div = document.createElement('div');
    div.className = 'event';
    const stamp = document.createElement('time');
    const created = Number(row?.created);
    stamp.textContent = Number.isFinite(created)
      ? new Date(created * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
      : '';
    const text = document.createElement('div');
    const title = document.createElement('strong');
    const kind = String(row?.kind || 'event');
    title.textContent = eventNames[kind] || kind.replaceAll('_', ' ');
    text.append(title);
    const p = document.createElement('p');
    p.textContent = formatEventDetail(row);
    text.append(p);
    div.append(stamp, text);
    return div;
  }

  function appendEvents(rows) {
    if (!Array.isArray(rows) || !rows.length) return;
    const timeline = $('timeline');
    const sticky = timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight <= 24;
    const frag = document.createDocumentFragment();
    for (const row of rows) {
      after = Math.max(after, Number(row?.id) || 0);
      try {
        frag.append(buildEventNode(row));
      } catch (err) {
        console.warn('Skipped malformed event row', err);
      }
    }
    if (frag.childNodes.length) {
      timeline.append(frag);
      if (sticky) timeline.scrollTop = timeline.scrollHeight;
    }
  }

  function encodePath(value) {
    return String(value).split('/').map(encodeURIComponent).join('/');
  }

  function makeExternalIcon() {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', 'ui-icon');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '1.5');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    const p1 = document.createElementNS(ns, 'path');
    p1.setAttribute('d', 'M5 11L11 5');
    const p2 = document.createElementNS(ns, 'path');
    p2.setAttribute('d', 'M6 5h5v5');
    svg.append(p1, p2);
    return svg;
  }

  async function outputs(id, parentSignal) {
    if (outputsAbort) outputsAbort.abort();
    outputsAbort = new AbortController();
    const signal = outputsAbort.signal;
    const onParentAbort = () => outputsAbort && outputsAbort.abort();
    if (parentSignal) {
      if (parentSignal.aborted) {
        outputsAbort.abort();
      } else {
        parentSignal.addEventListener('abort', onParentAbort, { once: true });
      }
    }
    try {
      const data = await api('/api/jobs/' + encodeURIComponent(id) + '/artifacts', undefined, {
        signal,
      });
      if (id !== active) return;
      const box = $('outputs');
      const frag = document.createDocumentFragment();
      const files = Array.isArray(data.artifacts) ? data.artifacts : [];
      for (const f of files) {
        const expId = String(f?.experiment || '');
        const fileName = String(f?.name || '');
        if (!expId || !fileName) continue;
        const shortExp = expId.slice(0, 16);
        const baseName = fileName.split('/').pop() || fileName;
        const url =
          '/api/jobs/' +
          encodeURIComponent(id) +
          '/artifacts/' +
          encodeURIComponent(expId) +
          '/' +
          encodePath(fileName);
        if (fileName.endsWith('.png')) {
          const fig = document.createElement('figure');
          const img = document.createElement('img');
          img.src = url;
          img.alt = 'Simulation plot ' + baseName + ' for ' + shortExp;
          const cap = document.createElement('figcaption');
          cap.textContent = 'Simulation plot · ' + shortExp;
          fig.append(img, cap);
          frag.append(fig);
        } else {
          const a = document.createElement('a');
          a.href = url;
          a.className = 'artifact-link';
          a.download = baseName;
          a.append(
            document.createTextNode('Download numerical data · ' + shortExp + ' '),
            makeExternalIcon(),
          );
          frag.append(a);
        }
      }
      box.replaceChildren(frag);
    } finally {
      if (parentSignal) parentSignal.removeEventListener('abort', onParentAbort);
    }
  }

  function renderHistory(jobs) {
    const list = Array.isArray(jobs) ? jobs : [];
    const sig =
      list.map((j) => [j.id, j.status, j.mode, j.created].join(':')).join('|') + '::' + active;
    if (sig === lastHistorySig) return;
    lastHistorySig = sig;
    const box = $('history');
    if (!list.length) {
      const empty = document.createElement('p');
      empty.className = 'fine';
      empty.textContent = 'Your first investigation will appear here.';
      box.replaceChildren(empty);
      return;
    }
    const frag = document.createDocumentFragment();
    for (const j of list) {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'history-row';
      b.dataset.jobId = j.id;
      if (j.id === active) b.setAttribute('aria-current', 'true');
      const t = document.createElement('strong');
      t.textContent = jobModeLabel(j.mode);
      const s = document.createElement('span');
      const created = Number(j.created);
      const stamp = Number.isFinite(created) ? new Date(created * 1000).toLocaleString() : '';
      const statusLabel = eventNames[j.status] || String(j.status || '').replaceAll('_', ' ');
      s.textContent = stamp ? stamp + ' · ' + statusLabel : statusLabel;
      b.append(t, s);
      b.addEventListener('click', () => {
        select(j.id);
      });
      frag.append(b);
    }
    box.replaceChildren(frag);
  }

  async function fetchHistory(signal) {
    if (!csrf) return;
    const data = await api('/api/me', undefined, { signal });
    if (data && typeof data.csrf_token === 'string' && data.csrf_token) {
      csrf = data.csrf_token;
    }
    renderHistory(data.jobs);
  }

  function clearPollTimer() {
    if (pollTimer !== null) {
      clearTimeout(pollTimer);
      pollTimer = null;
    }
  }

  function stopJobPolling() {
    pollRunning = false;
    clearPollTimer();
  }

  function nextPollDelayMs() {
    if (pollConsecutiveErrors <= 0) return POLL_INTERVAL_MS;
    const factor = 2 ** Math.min(pollConsecutiveErrors, 4);
    return Math.min(POLL_MAX_BACKOFF_MS, POLL_INTERVAL_MS * factor);
  }

  function scheduleNextPoll() {
    clearPollTimer();
    if (!pollRunning || !active || activeTerminalDrained || document.hidden) return;
    pollTimer = setTimeout(async () => {
      pollTimer = null;
      if (!pollRunning || !active || activeTerminalDrained || document.hidden) return;
      await refresh({ force: false });
      scheduleNextPoll();
    }, nextPollDelayMs());
  }

  function startJobPolling({ schedule = true } = {}) {
    if (!active || activeTerminalDrained) return;
    pollRunning = true;
    pollConsecutiveErrors = 0;
    if (schedule) scheduleNextPoll();
  }

  function syncHistoryCurrent() {
    const box = $('history');
    if (!box) return;
    for (const row of box.querySelectorAll('.history-row')) {
      if (row.dataset.jobId === active) {
        row.setAttribute('aria-current', 'true');
      } else {
        row.removeAttribute('aria-current');
      }
    }
  }

  function select(id, opts) {
    active = id;
    after = 0;
    loadedArtifactsId = '';
    activeTerminalDrained = false;
    lastActiveStatus = '';
    $('timeline').replaceChildren();
    $('outputs').replaceChildren();
    $('summary').textContent = '';
    $('summary').hidden = true;
    $('empty').hidden = true;
    $('active').hidden = false;
    $('state').textContent = 'Loading';
    $('state').className = 'state';
    $('run-title').textContent = 'Investigation';
    $('run-detail').textContent = 'Loading status...';
    $('elapsed').textContent = '-';
    $('requests').textContent = '0';
    $('tokens').textContent = '0';
    $('cancel').hidden = true;
    $('cancel').disabled = false;
    syncHistoryCurrent();
    startJobPolling({ schedule: false });
    const req = refresh({
      force: true,
      refreshHistory: Boolean(opts && opts.refreshHistory),
    });
    req.finally(() => {
      if (active === id) scheduleNextPoll();
    });
    return req;
  }

  async function refresh(opts) {
    const force = Boolean(opts && opts.force);
    const refreshHistory = Boolean(opts && opts.refreshHistory);
    if (!force && refreshInFlight) return;
    if (force && refreshAbort) refreshAbort.abort();
    const gen = ++refreshGen;
    const controller = new AbortController();
    refreshAbort = controller;
    refreshInFlight = true;
    try {
      let statusChanged = false;
      if (active) {
        const id = active;
        const [j, evData] = await Promise.all([
          api('/api/jobs/' + encodeURIComponent(id), undefined, {
            signal: controller.signal,
          }),
          api('/api/jobs/' + encodeURIComponent(id) + '/events?after=' + after, undefined, {
            signal: controller.signal,
          }),
        ]);
        if (gen !== refreshGen || id !== active) return;
        const prevStatus = lastActiveStatus;
        const nextStatus = String(j.status || '');
        lastActiveStatus = nextStatus;
        statusChanged = Boolean(prevStatus && nextStatus && prevStatus !== nextStatus);
        const isTerminal = terminal.has(j.status);
        $('state').textContent = eventNames[j.status] || nextStatus.replaceAll('_', ' ');
        $('state').className = 'state ' + j.status;
        $('run-title').textContent = jobModeLabel(j.mode);
        if (j.status === 'queued') {
          $('run-detail').textContent =
            'Queue position ' + (j.queue_position !== undefined ? j.queue_position : '-');
        } else if (j.started) {
          $('run-detail').textContent =
            'Started ' + new Date(j.started * 1000).toLocaleTimeString();
        } else {
          $('run-detail').textContent = 'Not started';
        }
        $('elapsed').textContent = j.started
          ? time((j.finished || Date.now() / 1000) - j.started)
          : 'Not started';
        const usage = j.usage && typeof j.usage === 'object' ? j.usage : {};
        $('requests').textContent = String(usage.requests || 0);
        $('tokens').textContent = (
          (Number(usage.input_tokens) || 0) + (Number(usage.output_tokens) || 0)
        ).toLocaleString();
        $('cancel').hidden = isTerminal;
        const events = Array.isArray(evData.events) ? evData.events : [];
        appendEvents(events);
        if (isTerminal) {
          if ($('summary').hidden) {
            $('summary').textContent = j.summary || '';
            $('summary').hidden = false;
          }
          if (loadedArtifactsId !== id) {
            await outputs(id, controller.signal);
            if (gen !== refreshGen || id !== active) return;
            loadedArtifactsId = id;
          }
          if (events.length < EVENT_PAGE_SIZE && loadedArtifactsId === id) {
            activeTerminalDrained = true;
            stopJobPolling();
          }
        }
      }
      if (refreshHistory || statusChanged) {
        await fetchHistory(controller.signal);
      }
      pollConsecutiveErrors = 0;
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      if (gen !== refreshGen) return;
      if (err && (err.status === 401 || err.status === 403)) {
        stopJobPolling();
        stopLeaseHeartbeat();
      } else {
        pollConsecutiveErrors += 1;
      }
      notice(err ? err.message : 'Request failed. Please try again.');
    } finally {
      if (refreshAbort === controller) {
        refreshAbort = null;
        refreshInFlight = false;
      }
    }
  }

  async function start(mode) {
    if (busy) return;
    if (mode === 'research') {
      const value = $('hypothesis').value.trim();
      if (value.length < MIN_HYPOTHESIS_LEN) {
        notice(
          'Enter a hypothesis of at least ' +
            MIN_HYPOTHESIS_LEN +
            ' characters to start an AI investigation.',
        );
        $('hypothesis').focus();
        return;
      }
    }
    busy = true;
    buttons();
    notice('');
    try {
      await session();
      const payload =
        mode === 'research' ? { mode, hypothesis: $('hypothesis').value.trim() } : { mode };
      const j = await api('/api/jobs', payload, { allowNewSession: true });
      await select(j.id, { refreshHistory: true });
    } catch (err) {
      notice(err ? err.message : 'Request failed. Please try again.');
    } finally {
      busy = false;
      buttons();
    }
  }

  $('research').addEventListener('click', () => start('research'));
  $('reproduce').addEventListener('click', () => start('reproduce'));
  $('cancel').addEventListener('click', async () => {
    if (cancelling || !active) return;
    cancelling = true;
    $('cancel').disabled = true;
    notice('');
    try {
      await api('/api/jobs/' + encodeURIComponent(active) + '/cancel', {}, { allowNewSession: false });
      await refresh({ force: true, refreshHistory: true });
    } catch (err) {
      notice(err ? err.message : 'Request failed. Please try again.');
    } finally {
      cancelling = false;
      $('cancel').disabled = false;
    }
  });

  window.addEventListener('pagehide', () => {
    leaseLeaving = true;
    stopLeaseHeartbeat();
    stopJobPolling();
    if (csrf && !leasePermanent && navigator.sendBeacon) {
      navigator.sendBeacon(
        '/api/session/leave',
        new Blob([JSON.stringify({ lease: leaseId, csrf })], { type: 'application/json' }),
      );
    }
  });

  window.addEventListener('pageshow', (event) => {
    if (!event.persisted) return;
    leaseLeaving = false;
    if (csrf && !leasePermanent) {
      startLeaseHeartbeat();
    }
    if (!document.hidden && active && !activeTerminalDrained) {
      startJobPolling({ schedule: false });
      refresh({ force: false }).finally(() => scheduleNextPoll());
    }
  });

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      clearPollTimer();
      return;
    }
    if (csrf && !leasePermanent) sendHeartbeat({ fromVisibility: true });
    if (active && !activeTerminalDrained) {
      startJobPolling({ schedule: false });
      refresh({ force: false }).finally(() => scheduleNextPoll());
    }
  });

  (async () => {
    const [bootResult, meResult] = await Promise.allSettled([
      api('/api/bootstrap'),
      api('/api/me'),
    ]);
    if (bootResult.status === 'rejected') {
      $('availability').textContent = 'Trial status is temporarily unavailable.';
      notice(
        bootResult.reason
          ? bootResult.reason.message
          : 'Unable to connect to preview service.',
      );
      return;
    }
    boot = bootResult.value;
    $('hypothesis').value = boot.default_hypothesis || '';
    $('allowance').textContent =
      Math.round((boot.wall_seconds || 600) / 60) +
      ' minutes · ' +
      (boot.experiments_per_job || 6) +
      ' simulation pairs';
    $('invitation-field').hidden = !boot.invitation_required;
    $('availability').textContent = boot.research_ready
      ? 'Up to ' + boot.daily_jobs + ' free investigations per day. Runs may queue during busy periods.'
      : 'Numerical demos are available now. AI investigations are temporarily offline.';
    buttons();
    if (meResult.status === 'fulfilled') {
      const me = meResult.value;
      csrf = me.csrf_token || '';
      startLeaseHeartbeat();
      const jobs = Array.isArray(me.jobs) ? me.jobs : [];
      renderHistory(jobs);
      if (jobs.length) {
        await select(jobs[0].id, { refreshHistory: false });
      }
    } else {
      const err = meResult.reason;
      if (!err || err.status !== 401) {
        notice(err ? err.message : 'Unable to load existing session.');
      }
    }
  })();
})();
