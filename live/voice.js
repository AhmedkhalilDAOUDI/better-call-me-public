(() => {
  'use strict';
  const token = new URLSearchParams(location.hash.slice(1)).get('token');
  history.replaceState(null, '', location.pathname);
  const id = location.pathname.split('/').at(-1);
  const $ = (name) => document.getElementById(name);
  let started = false, ended = false, connected = false, sessionReady = false, peer, microphone, channel, fallback, expiry;
  const pending = new AbortController();
  const transcript = [], delegated = new Set();
  const audio = $('remote'), start = $('start'), stop = $('stop'), play = $('play');
  const announce = (type, message) => {
    $('status').textContent = message;
    window.webkit?.messageHandlers?.hermesCall?.postMessage({type, message});
  };
  const redact = () => {
    pending.abort();
    clearTimeout(fallback); clearTimeout(expiry);
    channel?.close(); peer?.close();
    microphone?.getTracks().forEach((track) => track.stop());
    audio.srcObject = null;
    transcript.length = 0;
    start.disabled = stop.disabled = true;
    play.hidden = true;
  };
  function finish(type, message) {
    if (ended) return;
    ended = true;
    if (channel?.readyState === 'open') {
      try { channel.send(JSON.stringify({type:'session.close', event_id:crypto.randomUUID()})); } catch {}
    }
    redact();
    if (started && token) fetch('/v1/voice/' + id + '/end', {
      method:'POST', headers:{Authorization:'Bearer ' + token}, keepalive:true
    }).catch(() => {});
    announce(type, message);
  }
  window.hermesEndCall = () => finish('ended', 'Call ended.');
  stop.onclick = window.hermesEndCall;
  addEventListener('pagehide', window.hermesEndCall);
  play.onclick = () => audio.play().then(() => {play.hidden = true;}).catch(() => {});
  function setConnected() {
    if (!connected && !ended && sessionReady && channel?.readyState === 'open' && peer?.connectionState === 'connected') {
      connected = true;
      clearTimeout(fallback);
      announce('connected', 'Connected. You can speak now.');
    }
  }
  async function post(path, payload) {
    const result = await fetch('/v1/voice/' + id + '/' + path, {
      method:'POST', headers:{'Content-Type':'application/json',Authorization:'Bearer ' + token},
      body:JSON.stringify(payload), cache:'no-store', credentials:'omit', signal:pending.signal
    });
    if (!result.ok) throw Object.assign(new Error('Voice endpoint rejected the request'), {status:result.status});
    return result.json();
  }
  function update(type, did, content) {
    if (channel?.readyState !== 'open' || ended) return;
    channel.send(JSON.stringify({type, event_id:crypto.randomUUID(), delegation_id:did, content}));
  }
  async function handleEvent(e) {
    let event;
    try { event = JSON.parse(e.data); } catch { return; }
    if (!event || typeof event !== 'object') return;
    if (event.type === 'session.started') { sessionReady = true; setConnected(); return; }
    if (event.type === 'session.closed') { finish('ended', 'The voice session ended.'); return; }
    if (event.type === 'session.input_transcript.delta' && typeof event.delta === 'string') {
      transcript.push({text:event.delta.slice(0, 1200), start:event.start_ms, end:event.end_ms});
      if (transcript.length > 160) transcript.shift();
      return;
    }
    if (event.type !== 'session.delegation.created') return;
    const did = event.delegation?.id;
    if (typeof did !== 'string' || delegated.has(did) || delegated.size >= 24) return;
    delegated.add(did);
    update('session.thinking.append', did, '');
    // The event has an audio offset, not a textual request. Give late transcript deltas a short grace period.
    await new Promise((resolve) => setTimeout(resolve, 300));
    if (ended) return;
    const offset = event.delegation.offset_ms;
    const eligible = transcript.filter((row) => !Number.isFinite(offset) || !Number.isFinite(row.start) || row.start <= offset);
    const last = eligible.at(-1);
    const cutoff = Number.isFinite(last?.end) ? last.end - 12000 : -Infinity;
    const lastText = eligible.filter((row) => !Number.isFinite(row.end) || row.end >= cutoff)
      .slice(-25).map((row) => row.text).join('').trim().slice(-1200);
    if (!lastText) {
      update('session.commentary.append', did, 'I did not receive enough of the request. Please ask the caller to repeat it.');
      return;
    }
    const recent = eligible.slice(-90).map((row) => row.text).join('').trim().slice(-2400);
    try {
      const result = await post('delegate', {delegation_id:did,latest:lastText,recent});
      update('session.commentary.append', did, result.content);
    } catch {
      update('session.commentary.append', did, 'I could not check with Hermes right now. Do not say the requested action has been completed.');
    }
  }
  function gather(pc) {
    if (pc.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise((resolve) => {
      const listener = () => { if (pc.iceGatheringState === 'complete') done(); };
      const timer = setTimeout(done, 2500);
      function done(){clearTimeout(timer); pc.removeEventListener('icegatheringstatechange',listener); resolve();}
      pc.addEventListener('icegatheringstatechange',listener);
    });
  }
  if (!token || !/^[A-Za-z0-9_-]{1,128}$/.test(id)) {
    announce('error', 'This call link is missing its voice token.');
  } else if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia || !window.RTCPeerConnection) {
    announce('error', 'Use the HTTPS call URL in a browser with microphone and WebRTC support.');
  } else {
    start.disabled = false;
    announce('ready', 'Tap Start voice to turn on your microphone.');
  }
  start.onclick = async () => {
    if (started || ended) return;
    started = true;
    start.disabled = true; stop.disabled = false;
    $('status').textContent = 'Connecting…';
    fallback = setTimeout(() => finish('error', 'The voice connection did not open in time.'), 35000);
    try {
      microphone = await navigator.mediaDevices.getUserMedia({audio:true});
      if (ended) { microphone.getTracks().forEach((track) => track.stop()); return; }
      peer = new RTCPeerConnection();
      for (const track of microphone.getTracks()) peer.addTrack(track, microphone);
      peer.ontrack = (event) => {
        if (ended) return;
        audio.srcObject = event.streams[0] || new MediaStream([event.track]);
        audio.play().catch(() => { if (!ended) play.hidden = false; });
      };
      peer.onconnectionstatechange = () => {
        if (peer.connectionState === 'failed') finish('error', 'Audio connection lost.');
        else setConnected();
      };
      channel = peer.createDataChannel('oai-events');
      channel.onopen = setConnected;
      channel.onmessage = handleEvent;
      channel.onclose = () => finish('error', 'Voice service disconnected.');
      await peer.setLocalDescription(await peer.createOffer());
      await gather(peer);
      if (ended) return;
      const answer = await post('session', {sdp:peer.localDescription.sdp});
      if (ended) return;
      expiry = setTimeout(() => finish('ended', 'Call reached its time limit.'), answer.max_seconds * 1000);
      await peer.setRemoteDescription({type:'answer', sdp:answer.sdp});
    } catch (err) {
      const message = err?.name === 'NotAllowedError' ? 'Microphone permission was not granted.' :
        err?.status === 503 ? 'Live voice is not configured on Hermes.' :
        err?.status === 401 || err?.status === 403 ? 'The voice link has expired.' :
        err?.status === 429 ? 'The live voice limit was reached.' : 'Could not connect this call.';
      finish('error', message);
    }
  };
})();
