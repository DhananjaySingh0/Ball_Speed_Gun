/* Live camera: record a delivery, send it like an uploaded video, show the radar gun's speed. */
(function () {
  'use strict';

  const PT = window.PlainText;
  const $ = (id) => document.getElementById(id);
  const MAX_SECONDS = 8;
  let stream = null;
  let recorder = null;
  let timer = null;
  const deliveries = [];

  function show(id, visible, as = 'inline-flex') { $(id).style.display = visible ? as : 'none'; }

  function setStatus(text, kind) {
    $('liveSpeedStatusBadge').className = `measurement-pill ${kind}`;
    $('liveSpeedStatusBadge').textContent = text;
  }

  function switchMode(live) {
    $('modeCardLive').classList.toggle('active', live);
    $('modeCardVideo').classList.toggle('active', !live);
    $('modeCardLive').setAttribute('aria-pressed', String(live));
    $('modeCardVideo').setAttribute('aria-pressed', String(!live));
    $('liveModeView').classList.toggle('active', live);
    $('videoModeView').classList.toggle('active', !live);
    if (live) listCameras(); else stopCamera();
  }

  async function listCameras() {
    const devices = (await navigator.mediaDevices?.enumerateDevices?.() || []).filter((d) => d.kind === 'videoinput');
    if (!devices.length) return;
    const chosen = $('cameraDeviceSelect').value;
    $('cameraDeviceSelect').replaceChildren(...devices.map((d, i) =>
      new Option(d.label || `Camera ${i + 1}`, d.deviceId || 'default')));
    if (devices.some((d) => d.deviceId === chosen)) $('cameraDeviceSelect').value = chosen;
  }

  async function startCamera() {
    const device = $('cameraDeviceSelect').value;
    const video = { width: { ideal: 1920 }, height: { ideal: 1080 }, frameRate: { ideal: 60 } };
    if (device && device !== 'default') video.deviceId = { exact: device };
    else video.facingMode = { ideal: 'environment' };
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video, audio: false });
      $('liveVideo').srcObject = stream;
      await $('liveVideo').play();
    } catch (error) {
      console.error('Could not start the camera:', error);
      stopCamera();
      alert('We could not start the camera. Please allow camera access and try again.');
      return;
    }
    listCameras();   // names are only available once access is allowed
    const settings = stream.getVideoTracks()[0].getSettings();
    $('liveResolutionText').textContent = `${settings.width}x${settings.height}`;
    $('liveFpsText').textContent = `${Math.round(settings.frameRate || 0)} per second`;
    show('cameraPlaceholder', false);
    show('liveVideo', true, 'block');
    show('startCameraBtn', false);
    show('stopCameraBtn', true);
    show('recordDeliveryBtn', true);
    $('cameraStateBadge').className = 'status-pill online';
    $('cameraStateBadge').textContent = 'On';
    $('liveCameraBadge').className = 'hud-badge success';
    $('liveCameraBadgeText').textContent = 'Connected';
  }

  function stopCamera() {
    stopRecording();
    if (stream) stream.getTracks().forEach((track) => track.stop());
    stream = null;
    $('liveVideo').srcObject = null;
    show('cameraPlaceholder', true, 'block');
    show('liveVideo', false);
    show('startCameraBtn', true);
    show('stopCameraBtn', false);
    show('recordDeliveryBtn', false);
    $('cameraStateBadge').className = 'status-pill';
    $('cameraStateBadge').textContent = 'Off';
    $('liveCameraBadge').className = 'hud-badge warning';
    $('liveCameraBadgeText').textContent = 'Off';
  }

  function startRecording() {
    if (!stream) return;
    // MP4 first: the radar gun reader cannot work with the WebM files some browsers write
    const type = ['video/mp4;codecs=avc1', 'video/mp4', 'video/webm;codecs=vp9', 'video/webm']
      .find((t) => MediaRecorder.isTypeSupported(t));
    const chunks = [];
    recorder = new MediaRecorder(stream, { mimeType: type, videoBitsPerSecond: 12000000 });
    recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    recorder.onstop = () => analyze(chunks, type.startsWith('video/mp4') ? 'mp4' : 'webm');
    recorder.start();
    const started = Date.now();
    timer = setInterval(() => {
      const seconds = Math.floor((Date.now() - started) / 1000);
      $('liveRecordTimer').textContent = `00:${String(seconds).padStart(2, '0')}`;
      if (seconds >= MAX_SECONDS) stopRecording();
    }, 250);
    show('recordDeliveryBtn', false);
    show('stopRecordBtn', true);
    show('liveRecordIndicator', true, 'flex');
    setStatus('Recording the delivery...', 'calculating');
  }

  function stopRecording() {
    clearInterval(timer);
    if (recorder && recorder.state !== 'inactive') recorder.stop();
    show('stopRecordBtn', false);
    show('liveRecordIndicator', false);
    if (stream) show('recordDeliveryBtn', true);
  }

  async function api(url, options) {
    const response = await fetch(url, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || 'The server could not handle this delivery.');
    return data;
  }

  async function analyze(chunks, extension) {
    if (!chunks.length) return;
    $('recordDeliveryBtn').disabled = true;
    setStatus('Reading the radar gun...', 'calculating');
    const card = $('liveSpeedNumber').closest('.speed-hero-card');
    card.classList.add('is-calculating');
    $('liveSpeedNumber').textContent = 'Calculating';
    try {
      const form = new FormData();
      form.append('file', new File(chunks, `live_delivery_${Date.now()}.${extension}`));
      form.append('player_id', $('playerIdInput').value.trim());
      const upload = await api('/api/video/upload', { method: 'POST', body: form });
      const { task_id: id } = await api('/api/video/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ video_path: upload.file_path, player_id: upload.player_id })
      });
      let task = { status: 'processing' };
      while (task.status === 'processing' && !task.early_result) {   // the speed is enough here
        await new Promise((resolve) => setTimeout(resolve, 1000));
        task = await api(`/api/video/analysis_status/${id}`);
      }
      if (task.status === 'failed') throw new Error(task.error);
      showResult(task.status === 'processing' ? task.early_result : await api(`/api/video/analysis_result/${id}`));
    } catch (error) {
      console.error('Live delivery error:', error);
      setStatus(PT.problem(error.message, 'We could not read this delivery. Please record it again.'), 'not-measured');
      $('liveSpeedNumber').textContent = '--.-';
    } finally {
      card.classList.remove('is-calculating');
      $('recordDeliveryBtn').disabled = false;
    }
  }

  function showResult(result) {
    const kmh = result.release_speed_kmh;
    const found = typeof kmh === 'number';
    $('liveSpeedNumber').textContent = found ? kmh.toFixed(2) : '--.-';
    if (!found) {
      setStatus(result.rejection_reason || 'No radar gun reading', 'not-measured');
      return;
    }
    setStatus(`Radar gun: ${kmh.toFixed(2)} km/h`, 'measured');
    deliveries.unshift({ kmh: kmh.toFixed(2), time: new Date().toLocaleTimeString() });
    $('deliveryCountBadge').textContent = `${deliveries.length} Bowled`;
    $('liveDeliveriesList').replaceChildren(...deliveries.map((delivery, index) => {
      const row = document.createElement('div');
      row.style.cssText = 'display:flex; justify-content:space-between; padding:10px 14px; border:1px solid #e2e8f0; border-radius:8px;';
      row.textContent = `#${deliveries.length - index}  ${delivery.kmh} km/h  •  ${delivery.time}`;
      return row;
    }));
  }

  $('modeCardVideo').addEventListener('click', () => switchMode(false));
  $('modeCardLive').addEventListener('click', () => switchMode(true));
  $('startCameraBtn').addEventListener('click', startCamera);
  $('stopCameraBtn').addEventListener('click', stopCamera);
  $('recordDeliveryBtn').addEventListener('click', startRecording);
  $('stopRecordBtn').addEventListener('click', stopRecording);
})();
