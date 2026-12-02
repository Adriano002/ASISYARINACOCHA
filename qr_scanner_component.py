import streamlit as st

QR_SCANNER_COMPONENT = st.components.v2.component(
    name="mi_qr_scanner_v18",
    isolate_styles=False,
    html="""
    <div id="qr-wrapper">
        <div id="qr-reader" class="qr-reader-box"></div>
        <div id="qr-status" class="qr-status">Iniciando camara...</div>
        <div id="qr-error" class="qr-error" style="display:none;"></div>
    </div>
    """,
    css="""
    #qr-wrapper {
        width: 100%;
        max-width: 340px;
        margin: 0 auto;
    }

    #qr-wrapper .qr-reader-box {
        border-radius: 12px;
        overflow: hidden;
        border: 3px solid #E65100;
        background: #000;
        height: 320px;
        min-height: 320px;
        display: flex;
        align-items: center;
        justify-content: center;
    }

    #qr-wrapper .qr-reader-box video {
        border-radius: 8px;
        width: 100% !important;
        height: 100% !important;
        object-fit: cover;
    }

    #qr-wrapper .qr-status {
        text-align: center;
        font-size: 13px;
        margin-top: 8px;
        color: #666;
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
    }

    #qr-wrapper .qr-error {
        text-align: center;
        font-size: 13px;
        margin-top: 8px;
        color: #C62828;
        font-weight: 600;
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
        padding: 10px;
        border: 1px solid #C62828;
        border-radius: 6px;
        background: #f8d7da;
    }
    """,
    js="""
    const INSTANCES = new WeakMap();
    let _mountSeq = 0;

    function getSharedAudioCtx() {
        try {
            if (!window.__qrAudioCtx || window.__qrAudioCtx.state === 'closed') {
                const AC = window.AudioContext || window.webkitAudioContext;
                if (AC) window.__qrAudioCtx = new AC();
            }
            if (window.__qrAudioCtx && window.__qrAudioCtx.state === 'suspended') {
                window.__qrAudioCtx.resume().catch(() => {});
            }
            return window.__qrAudioCtx || null;
        } catch (_) {
            return null;
        }
    }

    function playTone(freq, dur, tipo, vol, delay) {
        const ctx = getSharedAudioCtx();
        if (!ctx) return;
        try {
            const t0 = ctx.currentTime + (delay || 0);
            const osc = ctx.createOscillator();
            const g = ctx.createGain();
            osc.type = tipo || 'sine';
            osc.frequency.setValueAtTime(freq, t0);
            g.gain.setValueAtTime(0.0001, t0);
            g.gain.exponentialRampToValueAtTime(Math.max(0.01, vol || 0.16), t0 + 0.012);
            g.gain.exponentialRampToValueAtTime(0.0001, t0 + (dur || 0.12));
            osc.connect(g);
            g.connect(ctx.destination);
            osc.start(t0);
            osc.stop(t0 + (dur || 0.12) + 0.02);
        } catch (_) {}
    }

    if (typeof window.__qrFeedback !== 'function') {
        window.__qrFeedback = function(kind) {
            const k = String(kind || '').toLowerCase();
            if (k === 'puntual' || k === 'reforzamiento') {
                playTone(880, 0.09, 'sine', 0.18, 0.0);
                playTone(1320, 0.14, 'sine', 0.18, 0.09);
            } else if (k === 'tardanza') {
                playTone(580, 0.11, 'triangle', 0.18, 0.0);
                playTone(440, 0.16, 'triangle', 0.18, 0.12);
            } else if (k === 'duplicado') {
                playTone(660, 0.07, 'sine', 0.12, 0.0);
                playTone(660, 0.07, 'sine', 0.12, 0.10);
            } else if (k === 'bloqueado') {
                playTone(240, 0.15, 'sawtooth', 0.20, 0.0);
                playTone(200, 0.15, 'sawtooth', 0.20, 0.17);
                playTone(170, 0.22, 'sawtooth', 0.22, 0.34);
            } else {
                playTone(300, 0.12, 'sawtooth', 0.16, 0.0);
                playTone(190, 0.18, 'sawtooth', 0.16, 0.13);
            }
        };
    }

    function ensureHtml5QrcodeLoaded() {
        if (typeof window.Html5Qrcode !== 'undefined') {
            return Promise.resolve();
        }
        if (window.__html5QrLoader) {
            return window.__html5QrLoader;
        }
        window.__html5QrLoader = new Promise((resolve, reject) => {
            const existing = document.querySelector('script[data-html5-qr="1"]');
            if (existing) {
                if (typeof window.Html5Qrcode !== 'undefined') {
                    resolve();
                    return;
                }
                existing.addEventListener('load', () => resolve(), { once: true });
                existing.addEventListener('error', () => {
                    window.__html5QrLoader = null;
                    reject(new Error('No se pudo cargar html5-qrcode.'));
                }, { once: true });
                return;
            }
            const s = document.createElement('script');
            s.src = 'https://unpkg.com/html5-qrcode@2.3.8/html5-qrcode.min.js';
            s.async = true;
            s.dataset.html5Qr = '1';
            s.onload = () => resolve();
            s.onerror = () => {
                window.__html5QrLoader = null;
                reject(new Error('No se pudo cargar el lector QR desde CDN.'));
            };
            document.head.appendChild(s);
        });
        return window.__html5QrLoader;
    }

    function stopAllTracks(rootEl) {
        if (!rootEl) return;
        try {
            const videos = rootEl.querySelectorAll('video');
            videos.forEach((v) => {
                try {
                    if (v.srcObject && typeof v.srcObject.getTracks === 'function') {
                        v.srcObject.getTracks().forEach((t) => {
                            try { t.stop(); } catch (_) {}
                        });
                    }
                    v.pause();
                    v.srcObject = null;
                } catch (_) {}
            });
        } catch (_) {}
    }

    function handleSoundData(data) {
        try {
            const snd = data && data.sound;
            if (snd && snd.kind && snd.nonce && snd.nonce !== window.__qrLastSoundNonce) {
                window.__qrLastSoundNonce = snd.nonce;
                if (typeof window.__qrFeedback === 'function') {
                    window.__qrFeedback(snd.kind);
                }
            }
        } catch (_) {}
    }

    export default function(component) {
        const { setTriggerValue, parentElement, data } = component;

        handleSoundData(data);

        // Si el componente sigue montado entre reruns de Streamlit, solo actualizamos referencias
        const existing = INSTANCES.get(parentElement);
        if (existing && !existing.destroyed) {
            existing.setTriggerValue = setTriggerValue;
            return existing.cleanup;
        }

        // Garantiza un solo lector activo a la vez en toda la pestaña
        if (window.__qrActiveCleanup && window.__qrActiveEl && window.__qrActiveEl !== parentElement) {
            try { window.__qrActiveCleanup(); } catch (_) {}
        }

        const readerEl = parentElement.querySelector('#qr-reader');
        const statusEl = parentElement.querySelector('#qr-status');
        const errorEl = parentElement.querySelector('#qr-error');
        const readerId = 'qr-reader-inst-' + (++_mountSeq);
        if (readerEl) {
            readerEl.id = readerId;
        }

        const ac = new AbortController();
        const state = {
            ac,
            destroyed: false,
            started: false,
            paused: false,
            scanner: null,
            initTimer: null,
            statusTimer: null,
            setTriggerValue,
            lastDni: null,
            lastTs: 0,
            cleanup: null,
        };

        const COOLDOWN_MS = 4500;

        function setStatus(txt) {
            if (!state.destroyed && statusEl) {
                statusEl.textContent = txt;
            }
        }

        function showError(txt) {
            if (!state.destroyed && errorEl) {
                errorEl.style.display = 'block';
                errorEl.textContent = txt;
            }
        }

        function teardown() {
            if (state.destroyed) return;
            state.destroyed = true;
            if (state.initTimer) {
                clearTimeout(state.initTimer);
                state.initTimer = null;
            }
            if (state.statusTimer) {
                clearTimeout(state.statusTimer);
                state.statusTimer = null;
            }
            try { state.ac.abort(); } catch (_) {}
            const sc = state.scanner;
            state.scanner = null;
            stopAllTracks(parentElement);
            if (sc) {
                try {
                    const stopP = Promise.resolve(sc.stop())
                        .catch(() => {})
                        .finally(() => {
                            try { sc.clear(); } catch (_) {}
                            stopAllTracks(parentElement);
                            if (readerEl) readerEl.innerHTML = '';
                        });
                    window.__qrLastStopPromise = stopP;
                } catch (_) {
                    try { sc.clear(); } catch (_) {}
                    stopAllTracks(parentElement);
                }
            } else if (readerEl) {
                readerEl.innerHTML = '';
            }
            INSTANCES.delete(parentElement);
            if (window.__qrActiveEl === parentElement) {
                window.__qrActiveEl = null;
                window.__qrActiveCleanup = null;
            }
        }

        state.cleanup = teardown;
        INSTANCES.set(parentElement, state);
        window.__qrActiveEl = parentElement;
        window.__qrActiveCleanup = teardown;

        // Desbloquear AudioContext al primer gesto del usuario
        const unlockAudio = () => getSharedAudioCtx();
        window.addEventListener('pointerdown', unlockAudio, { once: true, signal: ac.signal });
        window.addEventListener('keydown', unlockAudio, { once: true, signal: ac.signal });

        // Pausar/reanudar si cambia de pestaña sin dejar hilos colgados
        document.addEventListener('visibilitychange', () => {
            if (state.destroyed || !state.scanner || !state.started) return;
            try {
                if (document.hidden && !state.paused) {
                    state.paused = true;
                    state.scanner.pause(true);
                    setStatus('Camara en pausa (pestaña oculta)...');
                } else if (!document.hidden && state.paused) {
                    state.paused = false;
                    state.scanner.resume();
                    setStatus('Camara lista. Escanea un carnet QR...');
                }
            } catch (_) {}
        }, { signal: ac.signal });

        window.addEventListener('pagehide', teardown, { signal: ac.signal });
        window.addEventListener('beforeunload', teardown, { signal: ac.signal });

        function onDecode(decodedText) {
            if (state.destroyed) return;
            const raw = String(decodedText || '').trim();
            const match = raw.match(/\d{8}/);
            const dni = match ? match[0] : raw;
            if (!dni) return;
            const now = Date.now();
            if (dni === state.lastDni && (now - state.lastTs) < COOLDOWN_MS) {
                return;
            }
            state.lastDni = dni;
            state.lastTs = now;
            setStatus('QR detectado: ' + dni);
            if (state.statusTimer) clearTimeout(state.statusTimer);
            state.statusTimer = setTimeout(() => {
                state.statusTimer = null;
                if (!state.destroyed && state.started && !state.paused) {
                    setStatus('Camara lista. Escanea un carnet QR...');
                }
            }, 2500);
            try {
                state.setTriggerValue('qr_dni', dni);
            } catch (_) {}
        }

        async function startScanner() {
            if (state.destroyed || !readerEl) return;
            setStatus('Cargando lector QR...');
            try {
                if (window.__qrLastStopPromise) {
                    try { await Promise.resolve(window.__qrLastStopPromise); } catch (_) {}
                    window.__qrLastStopPromise = null;
                }
                await ensureHtml5QrcodeLoaded();
                if (state.destroyed) return;
                const sc = new window.Html5Qrcode(readerId, { verbose: false });
                state.scanner = sc;
                const cfg = {
                    fps: 12,
                    qrbox: { width: 220, height: 220 },
                    aspectRatio: 1.0,
                    disableFlip: false,
                };
                setStatus('Abriendo camara...');
                try {
                    await sc.start({ facingMode: 'environment' }, cfg, onDecode, () => {});
                } catch (_envErr) {
                    if (state.destroyed) return;
                    const cams = await window.Html5Qrcode.getCameras();
                    if (!cams || !cams.length) throw _envErr;
                    await sc.start(cams[0].id, cfg, onDecode, () => {});
                }
                if (state.destroyed) {
                    try { await sc.stop(); } catch (_) {}
                    try { sc.clear(); } catch (_) {}
                    stopAllTracks(parentElement);
                    return;
                }
                state.started = true;
                setStatus('Camara lista. Escanea un carnet QR...');
            } catch (err) {
                if (state.destroyed) return;
                setStatus('Sin acceso a camara');
                showError('No se pudo iniciar la camara: ' + (err && err.message ? err.message : String(err)));
            }
        }

        state.initTimer = setTimeout(() => {
            state.initTimer = null;
            startScanner();
        }, 80);

        return teardown;
    }
    """
)


def qr_scanner(key="qr_scanner", on_scan=None, sound_event=None):
    return QR_SCANNER_COMPONENT(
        key=key,
        data={"sound": sound_event},
        on_qr_dni_change=on_scan if on_scan is not None else (lambda: None),
    )
