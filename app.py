# app.py - Toeceyarina: Sistema de Asistencia y Disciplina Escolar I.E. Yarinacocha (D.S. 021-2026-MINEDU)
import base64, hashlib, hmac, ipaddress, json, logging, os, re, secrets, tempfile, threading, time
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from html import escape as _html_esc
from io import BytesIO
from pathlib import Path
import pandas as pd, plotly.express as px, streamlit as st
from db import DB_PATH, cursor, escribir, fmt_date, fmt_time, fmt_ts, leer_df, to_date, to_time, to_ts
from qr_scanner_component import qr_scanner
from schema import aplicar_schema
from sync import subir_bd
try:
    from streamlit_autorefresh import st_autorefresh
except ImportError:
    def st_autorefresh(**kwargs): pass
LOG_DIR = Path("logs"); LOG_DIR.mkdir(exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s", handlers=[logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8"), logging.StreamHandler()])
log = logging.getLogger("asistencia")
MESES_ES = ["", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"]
C_PRIMARIO, PBK_ITER, PBK_ALG, MAX_INTENTOS, MIN_BLOQUEO = "#B85C38", 260_000, "sha256", 3, 10
PUNTUAL, TARDANZA, FALTA, PERMISO, REF_ASISTIO = "Puntual", "Tardanza", "Falta", "Permiso", "Asistio"
ACC_PERDONADO, ACC_DERIVADO = "PERDONADO", "DERIVADO_DIRECCION"
VENT_CLASES, VENT_REF, TIPO_ASIST_EVENTO = "clases", "reforzamiento", "evento"
MAX_DIAS_PERMISO, HORAS_CIERRE_EVENTO, LIMITE_NUEVO, LIMITE_REINCIDENTE = 7, 2, 3, 3
QR_PROMPT_TIMEOUT_SEC = 10
COOKIE_NAME, SESSION_IDLE_SEC, SESSION_MAX_SEC, IP_RL_MAX, IP_RL_WIN = "ty_sid", 28800, 604800, 12, 300
@st.cache_resource
def _srv_state():
    sk_p, sec = Path(tempfile.gettempdir()) / f".ty_sk_{hashlib.sha256(str(Path(DB_PATH).resolve()).encode()).hexdigest()[:12]}", None
    try:
        if sk_p.exists() and len(raw := sk_p.read_bytes()) >= 32: sec = raw[:32]
        else:
            sec = secrets.token_bytes(32); sk_p.write_bytes(sec)
            try: os.chmod(sk_p, 0o600)
            except Exception: pass
    except Exception: sec = secrets.token_bytes(32)
    return {"sec": sec, "rl_lock": threading.Lock(), "ip_rl": {}, "bk_rl": {}, "exp_lock": threading.Lock(), "exp_last": 0.0, "r2_lock": threading.Lock(), "r2_last": 0.0}
_S = _srv_state()
_MEM_SECRET, _RL_LOCK, _IP_RL, _BK_RL = _S["sec"], _S["rl_lock"], _S["ip_rl"], _S["bk_rl"]
def _esc(v): return _html_esc("" if v is None else str(v), quote=True)
def _esc_br(v): return _esc(v).replace("\n", "<br/>")
def _clr_susp():
    try: _hay_suspensiones_temporales_activas.clear()
    except Exception: pass
def _clr_psico():
    for k in ("_psico_preguntar", "_psico_dni", "_psico_afirmativo", "_psico_timestamp"): st.session_state.pop(k, None)
def _cur_one(sql, p=()):
    with cursor() as (con, cur): cur.execute(sql, p); return cur.fetchone()
def _cur_all(sql, p=()):
    with cursor() as (con, cur): cur.execute(sql, p); return cur.fetchall()
def _flash(msg, tipo="success", icon=":material/check_circle:"):
    st.session_state["_flash_aviso"] = {"msg": msg, "tipo": tipo, "icon": icon}
def _render_flash(key="_flash_aviso", banner=False):
    av = st.session_state.pop(key, None)
    if not av or not av.get("msg"): return
    ic, tp = av.get("icon") or ":material/info:", av.get("tipo", "success")
    st.toast(av["msg"], icon=ic)
    if banner: (st.error if tp == "error" else (st.warning if tp == "warning" else (st.info if tp == "info" else st.success)))(av["msg"], icon=ic)
def _ok_rerun(ok, msg):
    if ok: _flash(msg, "success", ":material/check_circle:"); st.rerun()
    else: st.error(msg, icon=":material/error:")
def _frag_ok_rerun(ok, msg, key="_frag_aviso"):
    if ok: st.session_state[key] = {"msg": msg, "tipo": "success", "icon": ":material/check_circle:"}; st.rerun(scope="fragment")
    else: st.error(msg, icon=":material/error:")
def _clear_caches():
    try: st.cache_data.clear()
    except Exception: pass
def _backup_r2(ctx, async_mode=False):
    def _run():
        try: subir_bd(DB_PATH); return True
        except Exception as e: log.error(f"Fallo backup {ctx}: {e}"); return False
    if async_mode: threading.Thread(target=_run, daemon=True).start(); return True
    return _run()
def _hud(titulo, subtitulo="", icon="rocket_launch", badge=None):
    b_html = f"<span style='font-family:monospace;font-size:0.75rem;padding:3px 10px;border:1px solid currentColor;border-radius:4px;opacity:0.85;letter-spacing:0.08em;'>{_esc(badge)}</span>" if badge else ""
    st.markdown(f"<div style='display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid rgba(128,128,128,0.28);padding:0 0 10px 0;margin-bottom:14px;'><div><div style='font-size:1.55rem;font-weight:800;letter-spacing:-0.02em;line-height:1.15;'>{_esc(titulo)}</div><div style='font-size:0.82rem;opacity:0.72;letter-spacing:0.04em;text-transform:uppercase;margin-top:2px;'>{_esc(subtitulo)}</div></div>{b_html}</div>", unsafe_allow_html=True)
def _kpis(items):
    for col, (lbl, val) in zip(st.columns(len(items)), items):
        with col.container(border=True): st.metric(lbl, val)
@st.cache_data(ttl=120)
def _get_sec(idsec):
    r = _cur_one("SELECT s.id,s.turno_id,s.nombre AS seccion,g.nombre AS grado,t.nombre AS turno FROM secciones s JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE s.id=?", (idsec,))
    return dict(r) if r else None
def _get_al(idal):
    r = _cur_one("SELECT a.id,a.dni,a.nombres,a.apellido_paterno,a.apellido_materno,a.seccion_id,a.nombre_apoderado,a.telefono_apoderado,g.nombre AS grado,s.nombre AS seccion,t.nombre AS turno FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE a.id=?", (idal,))
    return dict(r) if r else None
def _sql_al_full(where, params=(), order=""): return [dict(r) for r in _cur_all(f"SELECT a.*,s.nombre AS seccion,g.nombre AS grado,t.nombre AS turno FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE {where} {order}", params)]
def _get_or_create_apo(cur, apo_n, apo_t):
    if not apo_n: return None
    cur.execute("SELECT id FROM apoderados WHERE nombre=? AND COALESCE(telefono,'')=?", (apo_n, apo_t or "")); f = cur.fetchone()
    if f: return f["id"]
    cur.execute("INSERT INTO apoderados(nombre,telefono) VALUES(?,?)", (apo_n, apo_t or None)); return cur.lastrowid
def _hilo_backup_programado():
    HORAS_BACKUP, ultimo_backup_fecha = ["09:00", "15:00"], None
    while True:
        try:
            ah = datetime.now(timezone.utc) - timedelta(hours=5); h_str, f_str = ah.strftime("%H:%M"), ah.strftime("%Y-%m-%d")
            if h_str in HORAS_BACKUP and ultimo_backup_fecha != f"{f_str}_{h_str}":
                try: subir_bd(DB_PATH); ultimo_backup_fecha = f"{f_str}_{h_str}"; log.info("Backup automático completado.")
                except Exception as e: log.error(f"Fallo backup automático: {e}")
        except Exception as e: log.error(f"Error en hilo backup: {e}")
        time.sleep(600)
def ahora(): return datetime.now(timezone.utc) - timedelta(hours=5)
def hoy_str(): return ahora().strftime("%Y-%m-%d")
def hoy_date(): return ahora().date()
def hora_corta(): return ahora().strftime("%H:%M")
def timestamp_str(): return ahora().strftime("%Y-%m-%d %H:%M:%S")
def es_fin_de_semana(fecha=None): return (fecha or ahora().date()).weekday() >= 5
def _safe_df(fn, default_cols=None):
    try: df = fn(); return pd.DataFrame(columns=default_cols or []) if df is None else df
    except Exception as e: log.warning("_safe_df: query fallo -> %s", e); return pd.DataFrame(columns=default_cols or [])
def confirmar_accion(clave, texto_boton="Confirmar", texto_check="¿Estás seguro de hacer esta acción?", tipo_boton="primary", icon=":material/check_circle:"):
    check = st.checkbox(texto_check, key=f"conf_{clave}")
    return bool(st.button(texto_boton, type=tipo_boton, key=f"btn_conf_{clave}", disabled=not check, icon=icon, use_container_width=True))
def grado_a_ui(g): return "" if g is None else {"1": "1ro", "2": "2do", "3": "3ro", "4": "4to", "5": "5to"}.get(str(g).strip(), g)
@st.cache_data(ttl=300, max_entries=512)
def generar_qr_bytes(dni, size=220):
    import qrcode
    qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=2); qr.add_data(str(dni).strip()); qr.make(fit=True)
    buf = BytesIO(); qr.make_image(fill_color="black", back_color="white").convert("RGB").save(buf, format="PNG"); return buf.getvalue()
def generar_qr(dni, size=220):
    from PIL import Image
    return Image.open(BytesIO(generar_qr_bytes(dni, size)))
def calcular_limite(es_reincidente): return LIMITE_REINCIDENTE if es_reincidente else LIMITE_NUEVO
def texto_ultima_oportunidad(): return "si llega tarde otra vez, mañana no podrá escanear."
def _columnas_responsive(n_items, max_cols=3): return st.columns(min(max(1, n_items), max_cols))
def _botones_lista(items, etiqueta_fn, key_fn, max_cols=3):
    clickeado, cols = None, st.columns(min(max(1, len(items)), max_cols))
    for i, item in enumerate(items):
        if cols[i % max_cols].button(etiqueta_fn(item), use_container_width=True, key=key_fn(item)): clickeado = item
    return clickeado
def hashear_password(password): salt = secrets.token_bytes(16); return f"pbkdf2_{PBK_ALG}${PBK_ITER}${salt.hex()}${hashlib.pbkdf2_hmac(PBK_ALG, password.encode('utf-8'), salt, PBK_ITER).hex()}"
def verificar_password(password, hash_guardado):
    if hash_guardado.startswith("pbkdf2_"):
        try:
            _, it, salt_hex, hash_hex = hash_guardado.split("$")
            return secrets.compare_digest(hashlib.pbkdf2_hmac(PBK_ALG, password.encode("utf-8"), bytes.fromhex(salt_hex), int(it)).hex(), hash_hex)
        except (ValueError, TypeError): return False
    return secrets.compare_digest(hashlib.sha256(password.encode()).hexdigest(), hash_guardado)
def _ip():
    try:
        raw = str(st.context.headers.get("X-Forwarded-For") or st.context.headers.get("Remote-Addr") or "").split(",")[0].strip().split()[0]
        return str(ipaddress.ip_address(raw.split("%")[0]))
    except Exception: return "local"
def _ua_hash():
    try: return hashlib.sha256(str(st.context.headers.get("User-Agent") or "").encode("utf-8", "ignore")).hexdigest()[:24]
    except Exception: return "none"
def _session_secret():
    s = os.environ.get("SESSION_SECRET", "").strip()
    if len(s) < 16:
        try: s = str(st.secrets.get("SESSION_SECRET", "")).strip()
        except Exception: pass
    if len(s) >= 16: return s.encode("utf-8")
    if (ds := _S.get("db_sec")): return ds
    try:
        r = _cur_one("SELECT valor FROM config WHERE clave=?", ("session_secret",))
        v = (r["valor"] if r else "") or ""
        if len(v) < 32:
            escribir("INSERT OR IGNORE INTO config(clave,valor) VALUES(?,?)", ("session_secret", secrets.token_hex(32)))
            r = _cur_one("SELECT valor FROM config WHERE clave=?", ("session_secret",))
            v = (r["valor"] if r else "") or ""
        if len(v) >= 32:
            _S["db_sec"] = v.encode("utf-8"); return _S["db_sec"]
    except Exception: pass
    return _MEM_SECRET
def _sign_sid(sid): return f"{sid}.{hmac.new(_session_secret(), sid.encode('utf-8'), 'sha256').hexdigest()[:32]}"
def _verify_signed_cookie(val):
    if not val or "." not in str(val): return None
    sid, sig = str(val).rsplit(".", 1)
    if not sid or len(sig) != 32: return None
    exp = hmac.new(_session_secret(), sid.encode("utf-8"), "sha256").hexdigest()[:32]
    return sid if hmac.compare_digest(sig, exp) else None
def _cookie_hash(sid): return hashlib.sha256(sid.encode("utf-8")).hexdigest()
def _cookie_raw():
    try: ck = st.context.cookies.get(COOKIE_NAME)
    except Exception: ck = None
    mem = st.session_state.get("_sid_cookie")
    if ck and mem and ck == mem: st.session_state.pop("_sid_cookie", None)
    return mem or ck
def _emitir_cookie_js(op, val="", max_age=SESSION_MAX_SEC):
    nm_j, val_j = json.dumps(COOKIE_NAME), json.dumps(val if op == "set" else "")
    ma = int(max_age) if op == "set" else 0
    st.components.v1.html(f"<script>(function(){{try{{var p=window.parent||window,d=p.document||document,isH=p.location&&p.location.protocol==='https:',xif=false;try{{xif=(p.top!==p.self)&&(p.top.location.origin!==p.location.origin);}}catch(ex){{xif=true;}}var ss=(isH&&xif)?'; SameSite=None; Secure':('; SameSite=Lax'+(isH?'; Secure':''));d.cookie={nm_j}+'='+encodeURIComponent({val_j})+'; Path=/; Max-Age={ma}'+(({ma}<=0)?'; Expires=Thu, 01 Jan 1970 00:00:00 GMT':'')+ss;}}catch(e){{}}}})();</script>", height=0)
def _safe_user(u):
    d = {k: v for k, v in dict(u).items() if k != "password"}
    d["bloqueado_hasta"] = fmt_ts(d.get("bloqueado_hasta")); return d
def _crear_sesion(uid):
    sid, now_ts = secrets.token_urlsafe(32), int(time.time())
    th, exp, uah, ip = _cookie_hash(sid), now_ts + SESSION_MAX_SEC, _ua_hash(), _ip()
    with cursor() as (con, cur):
        cur.execute("DELETE FROM sesiones WHERE activo=0 OR expira_en<?", (now_ts,))
        cur.execute("INSERT INTO sesiones(usuario_id,token_hash,ua_hash,ip,creado_en,ultimo_uso,expira_en,activo) VALUES(?,?,?,?,?,?,?,1)", (uid, th, uah, ip, now_ts, now_ts, exp))
    cv = _sign_sid(sid)
    st.session_state["_sid_cookie"], st.session_state["_cookie_sync"], st.session_state["_sid_hash"] = cv, ("set", cv, SESSION_MAX_SEC), th
    return cv
def _revocar_sesiones_usuario(uid, except_hash=None):
    if except_hash: escribir("UPDATE sesiones SET activo=0 WHERE usuario_id=? AND token_hash!=?", (uid, except_hash))
    else: escribir("UPDATE sesiones SET activo=0 WHERE usuario_id=?", (uid,))
def _validar_cookie_sesion():
    sid = _verify_signed_cookie(_cookie_raw())
    if not sid: return None
    th, now_ts, uah = _cookie_hash(sid), int(time.time()), _ua_hash()
    with cursor() as (con, cur):
        f = cur.execute("SELECT s.id AS sid_row,s.ua_hash,s.ultimo_uso,s.expira_en,u.* FROM sesiones s JOIN usuarios u ON s.usuario_id=u.id WHERE s.token_hash=? AND s.activo=1 AND u.activo=1", (th,)).fetchone()
        if not f: return None
        if now_ts > int(f["expira_en"]) or (now_ts - int(f["ultimo_uso"])) > SESSION_IDLE_SEC or not hmac.compare_digest(str(f["ua_hash"] or ""), uah):
            cur.execute("UPDATE sesiones SET activo=0 WHERE id=?", (f["sid_row"],)); return None
        if (now_ts - int(f["ultimo_uso"])) >= 60: cur.execute("UPDATE sesiones SET ultimo_uso=? WHERE id=?", (now_ts, f["sid_row"]))
    st.session_state["_sid_hash"] = th
    return _safe_user(f)
def _es_rol(u, *roles): return bool(u and u.get("rol") in roles)
def _req_rol(*roles):
    u = st.session_state.get("user")
    if _es_rol(u, *roles): return u
    st.error("Sin permisos para acceder a este módulo o acción.", icon=":material/lock:")
    if u: auditar(u.get("usuario", "?"), f"Acceso denegado (requiere {roles})")
    return None
def _rl_check(bucket, key, limit=IP_RL_MAX, win=IP_RL_WIN):
    now = time.time()
    with _RL_LOCK:
        arr = [t for t in bucket.get(key, []) if now - t < win]; bucket[key] = arr
        return len(arr) < limit
def _rl_hit(bucket, key, win=IP_RL_WIN):
    now = time.time()
    with _RL_LOCK: bucket[key] = [t for t in bucket.get(key, []) if now - t < win] + [now]
def _rl_clear(bucket, key):
    with _RL_LOCK: bucket.pop(key, None)
def auditar(usuario, accion, va=None, vn=None, tb=None, rid=None):
    try: escribir("INSERT INTO auditoria(usuario,accion,fecha,valor_anterior,valor_nuevo,tabla_afectada,registro_id,ip) VALUES(?,?,?,?,?,?,?,?)", (usuario, accion, timestamp_str(), va, vn, tb, rid, _ip()))
    except Exception as e: log.warning("audit: %s", e)
def _auditar_tx(cur, usuario, accion, va=None, vn=None, tb=None, rid=None):
    try: cur.execute("INSERT INTO auditoria(usuario,accion,fecha,valor_anterior,valor_nuevo,tabla_afectada,registro_id,ip) VALUES(?,?,?,?,?,?,?,?)", (usuario, accion, timestamp_str(), va, vn, tb, rid, _ip()))
    except Exception as e: log.warning("audit_tx: %s", e)
def cerrar_sesion():
    u, th = st.session_state.get("user"), st.session_state.get("_sid_hash")
    if not th and (sid := _verify_signed_cookie(_cookie_raw())): th = _cookie_hash(sid)
    if th: escribir("UPDATE sesiones SET activo=0 WHERE token_hash=?", (th,))
    if u: auditar(u["usuario"], "Logout")
    st.query_params.clear()
    for k in list(st.session_state.keys()): del st.session_state[k]
    st.session_state["_cookie_sync"] = ("del", "", 0)
def _bloqueado(u):
    if not u.get("bloqueado_hasta"): return False
    try:
        bh = datetime.strptime(str(u["bloqueado_hasta"])[:19], "%Y-%m-%d %H:%M:%S") if isinstance(u["bloqueado_hasta"], str) else u["bloqueado_hasta"]
        return ahora().replace(tzinfo=None) < bh.replace(tzinfo=None)
    except (ValueError, TypeError): return False
def autenticar(nombre_usuario, password):
    ip_cl = _ip()
    if not _rl_check(_IP_RL, ip_cl): return None, "Demasiados intentos fallidos desde esta red. Espera unos minutos."
    nombre_usuario = (nombre_usuario or "").strip().lower()
    with cursor() as (con, cur):
        cur.execute("SELECT * FROM usuarios WHERE LOWER(usuario)=? AND activo=1", (nombre_usuario,)); f = cur.fetchone()
        if not f:
            _rl_hit(_IP_RL, ip_cl); auditar(nombre_usuario or "desconocido", "Login fallido (usuario inexistente/inactivo)")
            return None, "Credenciales incorrectas."
        u = dict(f); u["bloqueado_hasta"] = fmt_ts(u.get("bloqueado_hasta"))
        if _bloqueado(u):
            lim = datetime.strptime(str(u["bloqueado_hasta"])[:19], "%Y-%m-%d %H:%M:%S")
            return None, f"Cuenta bloqueada temporalmente. Intenta en {max(1, int((lim - ahora().replace(tzinfo=None)).total_seconds() / 60) + 1)} min."
        if not verificar_password(password, u["password"]):
            _rl_hit(_IP_RL, ip_cl)
            it = (u.get("intentos_fallidos") or 0) + 1
            if it >= MAX_INTENTOS:
                cur.execute("UPDATE usuarios SET intentos_fallidos=0,bloqueado_hasta=? WHERE id=?", (to_ts(ahora() + timedelta(minutes=MIN_BLOQUEO)), u["id"]))
                _auditar_tx(cur, nombre_usuario, f"Cuenta bloqueada ({u['rol']}) por intentos fallidos", tb="usuarios", rid=u["id"])
                return None, f"Cuenta bloqueada temporalmente por {MIN_BLOQUEO} min."
            cur.execute("UPDATE usuarios SET intentos_fallidos=? WHERE id=?", (it, u["id"]))
            _auditar_tx(cur, nombre_usuario, f"Intento fallido de login ({u['rol']})", tb="usuarios", rid=u["id"])
            return None, "Credenciales incorrectas."
        _rl_clear(_IP_RL, ip_cl)
        cur.execute("UPDATE usuarios SET intentos_fallidos=0,bloqueado_hasta=NULL,ultimo_login=?,ultimo_ip=? WHERE id=?", (timestamp_str(), ip_cl, u["id"]))
        u["ultimo_login"] = timestamp_str(); return _safe_user(u), ""
@st.cache_data(ttl=60)
def _verificar_admin_activo(): return _cur_one("SELECT id FROM usuarios WHERE rol='Admin' AND activo=1") is not None
@st.cache_data(ttl=60)
def _hay_usuarios(): return (_cur_one("SELECT COUNT(*) AS n FROM usuarios")["n"] or 0) > 0
@st.cache_resource
def inicializar_bd():
    from sync import descargar_bd_si_no_existe; from db import DB_PATH; from pathlib import Path
    if not Path(DB_PATH).exists(): log.info("Descargando BD de R2 por primera vez (Caché Global)..."); descargar_bd_si_no_existe(str(DB_PATH))
    aplicar_schema(); _asegurar_schema_toe(); _seed(); log.info("Base de datos inicializada y lista para todos los usuarios."); return True
def _seed():
    with cursor() as (con, cur):
        cur.execute("SELECT COUNT(*) AS n FROM turnos")
        if cur.fetchone()["n"] == 0: cur.executemany("INSERT INTO turnos(nombre,hora_entrada,hora_salida,tolerancia_min) VALUES(?,?,?,?)", [("Mañana", "06:00", "12:25", 10), ("Tarde", "12:00", "18:10", 10)])
        cur.execute("SELECT COUNT(*) AS n FROM ventanas")
        if cur.fetchone()["n"] == 0:
            cur.execute("SELECT id FROM turnos WHERE nombre=?", ("Mañana",)); tm = cur.fetchone(); cur.execute("SELECT id FROM turnos WHERE nombre=?", ("Tarde",)); tt = cur.fetchone()
            sql_v = "INSERT INTO ventanas(turno_id,tipo,nombre,hora_apertura,hora_limite_puntual,hora_cierre,tolerancia_min,orden) VALUES(?,?,?,?,?,?,?,?)"
            if tm: cur.execute(sql_v, (tm["id"], "clases", "Clases mañana", "06:00", "06:55", "07:10", 10, 1)); cur.execute(sql_v, (tm["id"], "reforzamiento", "Reforzamiento mañana", "08:00", "08:00", "14:00", 0, 2))
            if tt: cur.execute(sql_v, (tt["id"], "reforzamiento", "Reforzamiento tarde", "10:00", "10:00", "10:20", 0, 1)); cur.execute(sql_v, (tt["id"], "clases", "Clases tarde", "12:00", "12:49", "18:10", 10, 2))
        cur.execute("SELECT COUNT(*) AS n FROM grados")
        if cur.fetchone()["n"] == 0: cur.executemany("INSERT INTO grados(nombre) VALUES(?)", [(g,) for g in ["1ro", "2do", "3ro", "4to", "5to"]])
        cur.execute("SELECT COUNT(*) AS n FROM usuarios")
        if cur.fetchone()["n"] == 0:
            init_pwd = os.environ.get("ADMIN_INIT_PASS", "").strip()
            if len(init_pwd) >= 8: cur.execute("INSERT INTO usuarios(usuario,password,rol,nombres,debe_cambiar_password,es_principal) VALUES(? ,?,'Admin','Administrador',0,1)", ("admin", hashear_password(init_pwd)))
@st.cache_data(ttl=30)
def modo_mantenimiento(): f = _cur_one("SELECT valor FROM config WHERE clave=?", ("mantenimiento",)); return bool(f and f["valor"] == "1")
def activar_mantenimiento(usuario, mensaje=""):
    if not _es_rol(usuario, "Admin"): return False
    q = "INSERT INTO config(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor"
    escribir(q, ("mantenimiento", "1")); escribir(q, ("mantenimiento_msg", mensaje or "")); _clear_caches(); auditar(usuario["usuario"], "Activo modo mantenimiento"); return True
def desactivar_mantenimiento(usuario):
    if not _es_rol(usuario, "Admin"): return False
    escribir("INSERT INTO config(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor", ("mantenimiento", "0")); _clear_caches(); auditar(usuario["usuario"], "Desactivo modo mantenimiento"); return True
def mensaje_mantenimiento(): f = _cur_one("SELECT valor FROM config WHERE clave=?", ("mantenimiento_msg",)); return f["valor"] if f else ""
def vista_mantenimiento():
    st.title("Sistema en mantenimiento"); msg = mensaje_mantenimiento()
    if msg: st.warning(msg)
    st.info("Vuelve a intentarlo mas tarde.")
@st.cache_data(ttl=30)
def obtener_periodo_activo():
    f = _cur_one("SELECT * FROM periodos WHERE activo=1 LIMIT 1")
    if not f: return None
    d = dict(f); d["fecha_inicio"], d["fecha_fin"], d["fecha_cierre"] = fmt_date(d.get("fecha_inicio")), fmt_date(d.get("fecha_fin")), fmt_ts(d.get("fecha_cierre")); return d
@st.cache_data(ttl=30)
def periodo_tiene_alumnos(pid): return (_cur_one("SELECT COUNT(*) AS n FROM alumnos WHERE periodo_id=? AND activo=1", (pid,))["n"] or 0) > 0
def sistema_bloqueado(): p = obtener_periodo_activo(); return not p or not periodo_tiene_alumnos(p["id"])
def listar_periodos(): return leer_df("SELECT id,nombre,fecha_inicio,fecha_fin,activo,cerrado FROM periodos ORDER BY id DESC")
def listar_periodos_cerrados(): return leer_df("SELECT id,nombre,fecha_inicio,fecha_fin,fecha_cierre FROM periodos WHERE cerrado=1 ORDER BY id DESC")
def activar_periodo(idp, usuario):
    if not _es_rol(usuario, "Admin"): return False, "Sin permisos."
    with cursor() as (con, cur):
        cur.execute("SELECT cerrado FROM periodos WHERE id=?", (idp,)); f = cur.fetchone()
        if not f: return False, "Periodo no encontrado."
        if f["cerrado"]: return False, "Ese periodo esta cerrado."
        cur.execute("UPDATE periodos SET activo=0"); cur.execute("UPDATE periodos SET activo=1 WHERE id=?", (idp,))
    _clear_caches(); auditar(usuario["usuario"], f"Activo periodo id={idp}", tb="periodos", rid=idp); _backup_r2("tras activar periodo", True); return True, "Periodo activado."
def info_periodo_con_alumnos(): return leer_df("SELECT p.id,p.nombre,p.fecha_inicio,p.fecha_fin,p.activo,p.cerrado,(SELECT COUNT(*) FROM alumnos a WHERE a.periodo_id=p.id AND a.activo=1) AS alumnos_activos,(SELECT COUNT(*) FROM alumnos a WHERE a.periodo_id=p.id) AS alumnos_total FROM periodos p ORDER BY p.id DESC")
@st.cache_data(ttl=60)
def listar_turnos(): return [{**dict(f), "hora_entrada": fmt_time(f["hora_entrada"]), "hora_salida": fmt_time(f["hora_salida"])} for f in _cur_all("SELECT * FROM turnos ORDER BY id")]
@st.cache_data(ttl=60)
def listar_ventanas(id_turno=None):
    filas = _cur_all("SELECT * FROM ventanas WHERE turno_id=? AND activo=1 ORDER BY orden,id", (id_turno,)) if id_turno else _cur_all("SELECT * FROM ventanas WHERE activo=1 ORDER BY turno_id,orden")
    return [{**dict(f), "hora_apertura": fmt_time(f["hora_apertura"]), "hora_limite_puntual": fmt_time(f["hora_limite_puntual"]), "hora_cierre": fmt_time(f["hora_cierre"])} for f in filas]
def _dia_dict(f): d = dict(f); d["fecha"], d["hora_entrada"] = fmt_date(d.get("fecha")), fmt_time(d.get("hora_entrada")); return d
@st.cache_data(ttl=60)
def _feriado_hoy_info(f_str):
    fer = _cur_one("SELECT descripcion FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='feriado' LIMIT 1", (to_date(f_str),))
    return (fer["descripcion"] or "") if fer else None
@st.cache_data(ttl=60)
def _eventos_del_dia(f_str):
    rows = _cur_all("SELECT d.descripcion,d.hora_entrada,COALESCE(t.nombre,'Ambos') AS turno,CASE WHEN (SELECT COUNT(*) FROM dias_especiales_secciones ds WHERE ds.dia_especial_id=d.id)>0 THEN 'algunas secciones' ELSE 'todo el colegio' END AS alcance FROM dias_especiales d LEFT JOIN turnos t ON d.turno_id=t.id WHERE d.fecha=? AND d.activo=1 AND d.tipo='evento' ORDER BY d.hora_entrada", (to_date(f_str),))
    return [{**dict(r), "hora_entrada": fmt_time(r["hora_entrada"])} for r in rows]
@st.cache_data(ttl=60)
def _dia_especial_hoy_cached(id_turno, f_str, id_seccion=None):
    with cursor() as (con, cur):
        cur.execute("SELECT * FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='feriado' LIMIT 1", (f_str,)); fer = cur.fetchone()
        if fer: return _dia_dict(fer)
        if id_seccion:
            cur.execute("SELECT d.* FROM dias_especiales d JOIN dias_especiales_secciones ds ON ds.dia_especial_id=d.id WHERE d.fecha=? AND d.activo=1 AND d.tipo='evento' AND ds.seccion_id=? AND (d.turno_id=? OR d.turno_id IS NULL) ORDER BY d.turno_id IS NULL,d.turno_id DESC,d.id DESC LIMIT 1", (f_str, id_seccion, id_turno)); r = cur.fetchone()
            if r: return _dia_dict(r)
        cur.execute("SELECT * FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='evento' AND turno_id=? AND id NOT IN (SELECT dia_especial_id FROM dias_especiales_secciones) ORDER BY id DESC LIMIT 1", (f_str, id_turno)); r = cur.fetchone()
        if r: return _dia_dict(r)
        cur.execute("SELECT * FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='evento' AND turno_id IS NULL AND id NOT IN (SELECT dia_especial_id FROM dias_especiales_secciones) ORDER BY id DESC LIMIT 1", (f_str,)); r = cur.fetchone()
        return _dia_dict(r) if r else None
def dia_especial_hoy(id_turno, fecha, id_seccion=None):
    return _dia_especial_hoy_cached(id_turno, fmt_date(fecha), id_seccion)
def ventana_activa_para_alumno(id_turno, fecha, id_seccion=None):
    dia = dia_especial_hoy(id_turno, fecha, id_seccion)
    if dia and dia["tipo"] == "feriado": return None
    h = hora_corta()
    for v in listar_ventanas(id_turno):
        ap, ci, lim = v["hora_apertura"], v["hora_cierre"], v["hora_limite_puntual"] or v["hora_apertura"]
        if v["tipo"] == VENT_CLASES and dia and dia["tipo"] == "evento":
            ap = dia["hora_entrada"]; hh, mm = map(int, ap.split(":")); base = datetime(2000, 1, 1, hh, mm)
            ci, lim = (base + timedelta(hours=HORAS_CIERRE_EVENTO)).strftime("%H:%M"), (base + timedelta(minutes=v["tolerancia_min"] or 0)).strftime("%H:%M")
        if ap <= h <= ci:
            es_ev = bool(dia and dia["tipo"] == "evento" and v["tipo"] == VENT_CLASES)
            return {**v, "hora_apertura_efectiva": ap, "hora_limite_efectiva": lim, "hora_cierre_efectiva": ci, "es_evento": es_ev, "evento_nombre": dia.get("descripcion") if es_ev else None, "dia_especial_id": dia.get("id") if es_ev else None, "contar_como_clases": bool(dia.get("contar_como_clases")) if es_ev else False}
    return None
@st.cache_data(ttl=60)
def listar_grados(): return [dict(f) for f in _cur_all("SELECT * FROM grados ORDER BY nombre")]
@st.cache_data(ttl=60)
def secciones_por_grado(idg): return [dict(f) for f in _cur_all("SELECT * FROM secciones WHERE grado_id=? ORDER BY nombre", (idg,))]
@st.cache_data(ttl=60)
def secciones_por_turno(idt): return [dict(f) for f in _cur_all("SELECT s.*,g.nombre AS grado FROM secciones s JOIN grados g ON s.grado_id=g.id WHERE s.turno_id=? ORDER BY g.nombre,s.nombre", (idt,))]
@st.cache_data(ttl=30)
def alumnos_de_seccion(idsec): return leer_df("SELECT a.id,a.dni,a.nombres,a.apellido_paterno,a.apellido_materno,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS nombre_completo FROM alumnos a WHERE a.seccion_id=? AND a.activo=1 ORDER BY a.apellido_paterno,a.apellido_materno,a.nombres", (idsec,))
def buscar_alumnos(texto, idg=None, idsec=None, limite=200):
    q, p = "SELECT a.id,a.dni,a.nombres,a.apellido_paterno,a.apellido_materno,g.id AS grado_id,g.nombre AS grado,s.id AS seccion_id,s.nombre AS seccion,t.nombre AS turno,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS nombre_completo FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE a.activo=1", []
    if texto:
        for w in [x.strip() for x in texto.split() if x.strip()]: q += " AND (a.dni LIKE ? OR a.nombres LIKE ? OR a.apellido_paterno LIKE ? OR a.apellido_materno LIKE ?)"; pat = f"%{w}%"; p += [pat, pat, pat, pat]
    if idg: q += " AND g.id=?"; p.append(idg)
    if idsec: q += " AND s.id=?"; p.append(idsec)
    q += " ORDER BY a.apellido_paterno LIMIT ?"; p.append(limite); return leer_df(q, p)
def _buscar_alumno_por_dni(dni):
    f = _cur_one("SELECT a.id,a.dni,a.nombres,a.apellido_paterno,a.apellido_materno,s.id AS seccion_id,s.nombre AS seccion,g.nombre AS grado,t.id AS turno_id,t.nombre AS turno FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE a.dni=? AND a.activo=1", (dni,))
    return dict(f) if f else None
def _nombre_completo(a): return (a['apellido_paterno'] + " " + (a['apellido_materno'] or "") + ", " + a['nombres']).strip(", ")
def crear_alumno(dni, nombres, ap, am, idsec, apo_n, apo_t, usuario):
    per = obtener_periodo_activo()
    if not per: return False, "No hay periodo activo."
    try:
        with cursor() as (con, cur):
            ida = _get_or_create_apo(cur, apo_n, apo_t)
            cur.execute("INSERT INTO alumnos(dni,nombres,apellido_paterno,apellido_materno,seccion_id,apoderado_id,nombre_apoderado,telefono_apoderado,periodo_id) VALUES(?,?,?,?,?,?,?,?,?)", (dni, nombres, ap, am or None, idsec, ida, apo_n or None, apo_t or None, per["id"]))
        _clear_caches(); auditar(usuario["usuario"], "Creo alumno DNI " + dni, tb="alumnos"); return True, "Alumno " + nombres + " creado."
    except Exception as e:
        if "unique" in str(e).lower() or "duplicate" in str(e).lower(): return False, "Ya existe un alumno con DNI " + dni
        log.error("crear_alumno: %s", e); return False, "Error al crear el alumno."
def editar_alumno(idal, apo_n, apo_t, idsec, dni, usuario):
    with cursor() as (con, cur):
        cur.execute("SELECT g.nombre AS grado,s.nombre AS seccion FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE a.id=?", (idal,))
        viejo = cur.fetchone(); old_txt = f"{viejo['grado']} {viejo['seccion']}" if viejo else "?"
        cur.execute("UPDATE alumnos SET apoderado_id=?,nombre_apoderado=?,telefono_apoderado=?,seccion_id=? WHERE id=?", (_get_or_create_apo(cur, apo_n, apo_t), apo_n or None, apo_t or None, idsec, idal))
        cur.execute("SELECT g.nombre AS grado,s.nombre AS seccion FROM secciones s JOIN grados g ON s.grado_id=g.id WHERE s.id=?", (idsec,))
        nuevo = cur.fetchone(); new_txt = f"{nuevo['grado']} {nuevo['seccion']}" if nuevo else "?"
    _clear_caches(); auditar(usuario["usuario"], f"Movio alumno DNI {dni} de {old_txt} a {new_txt}" if old_txt != new_txt else f"Edito alumno DNI {dni}", tb="alumnos", rid=idal); return True, "Alumno editado."
def retirar_alumno(idal, dni, usuario):
    if not _es_rol(usuario, "Admin"): return False, "Sin permisos."
    escribir("UPDATE alumnos SET activo=0,retirado_en=? WHERE id=?", (timestamp_str(), idal)); _clear_caches(); auditar(usuario["usuario"], "Desactivo alumno DNI " + dni, tb="alumnos", rid=idal); return True, "Alumno desactivado."
def reactivar_alumno(idal, dni, usuario):
    if not _es_rol(usuario, "Admin"): return False, "Sin permisos."
    escribir("UPDATE alumnos SET activo=1,retirado_en=NULL WHERE id=?", (idal,)); _clear_caches(); auditar(usuario["usuario"], "Reactivo alumno DNI " + dni, tb="alumnos", rid=idal); return True, "Alumno reactivado."
def _normalizar_grado(n): return {"1°": "1ro", "2°": "2do", "3°": "3ro", "4°": "4to", "5°": "5to", "1o": "1ro", "2o": "2do", "3o": "3ro", "4o": "4to", "5o": "5to", "1ero": "1ro", "3ero": "3ro"}.get((n or "").strip().title(), (n or "").strip().title())
def validar_importacion(df, mapeo):
    errs, val, vistos = [], [], {}
    def _limpiar(v):
        if v is None: return ""
        if isinstance(v, float): return "" if pd.isna(v) else (str(int(v)) if v == int(v) else str(v))
        if isinstance(v, int): return str(v)
        s = str(v).strip()
        if s.endswith(".0") and s[:-2].isdigit(): s = s[:-2]
        return "" if s.lower() == "nan" else s
    grados_set = {r["nombre"] for r in _cur_all("SELECT nombre FROM grados")}
    for idx, fila in df.iterrows():
        nf = idx + 2
        try:
            dni, nom, ap = _limpiar(fila[mapeo["dni"]]), _limpiar(fila[mapeo["nombres"]]), _limpiar(fila[mapeo["apellido_paterno"]])
            am = _limpiar(fila[mapeo["apellido_materno"]]) if mapeo.get("apellido_materno") else ""
            gr, sec, tur = _normalizar_grado(_limpiar(fila[mapeo["grado"]])), _limpiar(fila[mapeo["seccion"]]).upper(), _limpiar(fila[mapeo["turno"]]).lower()
            an = _limpiar(fila[mapeo["apoderado_nombre"]]) if mapeo.get("apoderado_nombre") else ""
            at = _limpiar(fila[mapeo["apoderado_telefono"]]) if mapeo.get("apoderado_telefono") else ""
            if not dni: errs.append({"fila": nf, "motivo": "DNI vacio"}); continue
            if not re.fullmatch(r"\d{8}", dni): errs.append({"fila": nf, "motivo": f"DNI invalido '{dni}'"}); continue
            if dni in vistos: errs.append({"fila": nf, "motivo": f"DNI {dni} duplicado"}); continue
            if not nom or not ap or not gr or not sec: errs.append({"fila": nf, "motivo": "Faltan campos"}); continue
            if gr not in grados_set: errs.append({"fila": nf, "motivo": f"Grado '{gr}' no existe"}); continue
            if tur in ("mañana", "manana", "m", "am", "mñ"): tn = "Mañana"
            elif tur in ("tarde", "t", "tm", "pm"): tn = "Tarde"
            else: errs.append({"fila": nf, "motivo": f"Turno '{tur}'"}); continue
            vistos[dni] = nf; val.append({"dni": dni, "nombres": nom, "apellido_paterno": ap, "apellido_materno": am, "grado": gr, "seccion": sec, "turno": tn, "apoderado_nombre": an, "apoderado_telefono": at})
        except (KeyError, ValueError, TypeError) as e: errs.append({"fila": nf, "motivo": f"Error: {e}"})
    return val, errs, {"total": len(df), "validas": len(val), "errores": len(errs)}
def insertar_alumnos_validos(val):
    per = obtener_periodo_activo()
    if not per: return 0, 0, ["No hay periodo activo."]
    if not val: return 0, 0, ["Lista vacia."]
    pid, ins, reac, errs = per["id"], 0, 0, []
    with cursor() as (con, cur):
        cur.execute("SELECT id,nombre FROM turnos"); mapa_turnos = {r["nombre"]: r["id"] for r in cur.fetchall()}
        cur.execute("SELECT id,nombre FROM grados"); mapa_grados = {r["nombre"]: r["id"] for r in cur.fetchall()}
        cur.execute("SELECT id,nombre,grado_id,turno_id FROM secciones"); mapa_secciones = {(r["nombre"], r["grado_id"], r["turno_id"]): r["id"] for r in cur.fetchall()}
        dni_list, mapa_alumnos = [d["dni"] for d in val], {}
        for i in range(0, len(dni_list), 500):
            ch = dni_list[i:i + 500]; cur.execute(f"SELECT id,dni FROM alumnos WHERE dni IN ({','.join('?'*len(ch))})", ch)
            for r in cur.fetchall(): mapa_alumnos[r["dni"]] = r["id"]
        cur.execute("SELECT id,nombre,COALESCE(telefono,'') AS tel FROM apoderados"); mapa_apoderados = {(r["nombre"], r["tel"]): r["id"] for r in cur.fetchall()}
        for d in val:
            gid, tid = mapa_grados.get(d["grado"]), mapa_turnos.get(d["turno"])
            if gid and tid and (d["seccion"], gid, tid) not in mapa_secciones:
                cur.execute("INSERT INTO secciones(nombre,grado_id,turno_id) VALUES(?,?,?)", (d["seccion"], gid, tid)); mapa_secciones[(d["seccion"], gid, tid)] = cur.lastrowid
            if d["apoderado_nombre"]:
                k = (d["apoderado_nombre"], d["apoderado_telefono"] or "")
                if k not in mapa_apoderados: cur.execute("INSERT INTO apoderados(nombre,telefono) VALUES(?,?)", (d["apoderado_nombre"], d["apoderado_telefono"] or None)); mapa_apoderados[k] = cur.lastrowid
        for d in val:
            try:
                gid, tid = mapa_grados.get(d["grado"]), mapa_turnos.get(d["turno"])
                if not gid or not tid: errs.append(f"{d['dni']}: grado/turno no encontrado"); continue
                idsec = mapa_secciones.get((d["seccion"], gid, tid))
                if not idsec: errs.append(f"{d['dni']}: seccion no encontrada"); continue
                ida, aid = mapa_apoderados.get((d["apoderado_nombre"], d["apoderado_telefono"] or "")) if d["apoderado_nombre"] else None, mapa_alumnos.get(d["dni"])
                if aid:
                    cur.execute("UPDATE alumnos SET nombres=?,apellido_paterno=?,apellido_materno=?,seccion_id=?,apoderado_id=?,nombre_apoderado=?,telefono_apoderado=?,periodo_id=?,activo=1,retirado_en=NULL WHERE id=?", (d["nombres"], d["apellido_paterno"], d["apellido_materno"] or None, idsec, ida, d["apoderado_nombre"] or None, d["apoderado_telefono"] or None, pid, aid)); reac += 1
                else:
                    cur.execute("INSERT INTO alumnos(dni,nombres,apellido_paterno,apellido_materno,seccion_id,apoderado_id,nombre_apoderado,telefono_apoderado,periodo_id,activo) VALUES(?,?,?,?,?,?,?,?,?,1)", (d["dni"], d["nombres"], d["apellido_paterno"], d["apellido_materno"] or None, idsec, ida, d["apoderado_nombre"] or None, d["apoderado_telefono"] or None, pid)); ins += 1
            except Exception as e: errs.append(f"{d['dni']}: {e}")
    _clear_caches(); log.info("Import: %d nuevos, %d actualizados, %d errs", ins, reac, len(errs)); return ins, reac, errs
def _fecha_ultimo_desbloqueo(idal): f = _cur_one("SELECT fecha_fin FROM bloqueos WHERE alumno_id=? AND activo=0 AND fecha_fin IS NOT NULL ORDER BY fecha_fin DESC LIMIT 1", (idal,)); return f["fecha_fin"] if f else None
def _es_reincidente(idal): return _fecha_ultimo_desbloqueo(idal) is not None
def contar_tardanzas_desde_ultimo_desbloqueo(idal):
    desde = _fecha_ultimo_desbloqueo(idal)
    if desde is None:
        r = _cur_one("SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0 AND periodo_id=(SELECT id FROM periodos WHERE activo=1 LIMIT 1)", (idal,))
    else:
        desde_s = desde.strftime("%Y-%m-%d %H:%M:%S") if hasattr(desde, "strftime") else str(desde).strip()
        if len(desde_s) == 10: desde_s += " 23:59:59"
        desde_d = to_date(desde_s[:10])
        r = _cur_one('SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0 AND (fecha > ? OR (fecha = ? AND COALESCE("timestamp", \'\') > ?))', (idal, desde_d, desde_d, desde_s))
    return r["n"] or 0
def contar_tardanzas_injustificadas(idal, pid=None):
    r = _cur_one("SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0 AND periodo_id=?", (idal, pid)) if pid is not None else _cur_one("SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0", (idal,))
    return r["n"] or 0
def alumno_bloqueado(idal):
    f = _cur_one("SELECT * FROM bloqueos WHERE alumno_id=? AND activo=1 ORDER BY id DESC LIMIT 1", (idal,))
    if not f: return None
    d = dict(f); d["fecha_inicio"], d["fecha_fin"] = fmt_date(d.get("fecha_inicio")), fmt_ts(d.get("fecha_fin")); return d
def crear_bloqueo(idal, motivo, usuario, origen="automatico"): escribir("INSERT INTO bloqueos(alumno_id,motivo,activo,fecha_inicio,creado_por,origen) VALUES(?,?,1,?,?,?)", (idal, motivo, hoy_str(), usuario["usuario"], origen)); auditar(usuario["usuario"], f"Bloqueo {origen} alumno_id={idal}", tb="bloqueos", rid=idal)
def liberar_bloqueo(idal, usuario, obs=""): escribir("UPDATE bloqueos SET activo=0,fecha_fin=?,liberado_por=? WHERE alumno_id=? AND activo=1", (timestamp_str(), usuario["usuario"], idal)); auditar(usuario["usuario"], f"Libero bloqueo alumno_id={idal}. Obs: {obs}", tb="bloqueos", rid=idal)
def historial_bloqueos_alumno(alumno_id): return leer_df("SELECT id,motivo,activo,fecha_inicio,fecha_fin,creado_por,origen,liberado_por FROM bloqueos WHERE alumno_id=? ORDER BY id DESC", (alumno_id,))
def listar_bloqueados(): return leer_df("SELECT b.id,a.id AS alumno_id,a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,g.nombre AS grado,s.nombre AS seccion,t.nombre AS turno,b.motivo,b.fecha_inicio,COALESCE(b.origen,'automatico') AS origen FROM bloqueos b JOIN alumnos a ON b.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE b.activo=1 ORDER BY b.fecha_inicio DESC")
def obtener_auditoria(limite=500): return leer_df("SELECT id,usuario,accion,fecha,ip FROM auditoria ORDER BY id DESC LIMIT ?", (int(limite),))
def limpiar_asistencias_antiguas(meses_a_mantener):
    from datetime import datetime, timedelta; from db import cursor, log
    fecha_limite = (datetime.now() - timedelta(days=meses_a_mantener * 30)).strftime("%Y-%m-%d")
    with cursor() as (con, cur):
        cur.execute("SELECT COUNT(*) as n FROM asistencias WHERE fecha < ?", (fecha_limite,)); ta = cur.fetchone()["n"]
        cur.execute("SELECT COUNT(*) as n FROM tardanzas WHERE fecha < ?", (fecha_limite,)); tt = cur.fetchone()["n"]
        if ta == 0 and tt == 0: return 0, 0, fecha_limite
        cur.execute("DELETE FROM asistencias WHERE fecha < ?", (fecha_limite,)); cur.execute("DELETE FROM tardanzas WHERE fecha < ?", (fecha_limite,)); cur.execute("VACUUM")
    log.info(f"Limpieza: {ta} asistencias y {tt} tardanzas eliminadas antes de {fecha_limite}."); return ta, tt, fecha_limite
def registrar_asistencia_manual_pasada(dni, fecha_str, estado, usuario, obs=""):
    al = _buscar_alumno_por_dni(dni)
    if not al: return False, "Alumno no encontrado."
    fd, p = to_date(fecha_str), obtener_periodo_activo(); pid = p["id"] if p else None
    with cursor() as (con, cur):
        ex = cur.execute("SELECT id FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo='clases'", (al["id"], fd)).fetchone()
        if ex:
            cur.execute("UPDATE asistencias SET estado=?,observacion=?,origen='manual_pasado' WHERE id=?", (estado, obs, ex["id"]))
        else:
            cur.execute("INSERT INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,observacion,origen,periodo_id) VALUES(?,?,NULL,'clases','00:00',?,0,?,'manual_pasado',?)", (al["id"], fd, estado, obs, pid))
    auditar(usuario["usuario"], f"Registro manual pasado {fecha_str} DNI {dni} -> {estado}", tb="asistencias", rid=al["id"])
    return True, f"{_nombre_completo(al)} marcado como {estado} ({fecha_str})."
def vista_mantenimiento_datos():
    if not (usuario := _req_rol("Admin")): return
    _hud("Mantenimiento y Datos", "Contingencia, limpieza, usuarios, respaldos y auditoría", icon="build", badge="ADMINISTRACIÓN")
    tabs = st.tabs([
        ":material/edit_calendar: Registro Manual (Pasado)",
        ":material/cleaning_services: Limpiar Base de Datos (R2)",
        ":material/admin_panel_settings: Usuarios",
        ":material/cloud_sync: Backup",
        ":material/policy: Auditoría y Periodos",
    ])
    with tabs[0]:
        st.info("Usa esta opción si hubo caída de internet o luz y se tomó asistencia en papel.", icon=":material/info:")
        fecha_str = st.date_input("Selecciona la fecha a registrar", max_value=hoy_date(), key="fecha_pasado").strftime("%Y-%m-%d")
        idsec = _selector_grado_seccion("mant_sel", "Elige el grado")
        if idsec and (sec := _get_sec(idsec)):
            if st.button("Regresar a grados", key="mant_volver_grados", icon=":material/arrow_back:"): st.session_state.pop("mant_sel_idsec", None); st.rerun()
            st.subheader(f"{sec['grado']} {sec['seccion']} — Turno {sec['turno']}", icon=":material/groups:")
            df = alumnos_de_seccion(idsec)
            if not df.empty:
                st.caption(f"{len(df)} alumnos. Marca el estado para **{fecha_str}**.")
                for _, al in df.iterrows():
                    with st.container(border=True):
                        cols = st.columns([4, 1, 1, 1]); cols[0].write(f"**{al['nombre_completo']}**")
                        for col, est, lbl, pref, ic, kw in [(cols[1], PUNTUAL, "Puntual", "punt", ":material/check_circle:", {"type": "primary"}), (cols[2], TARDANZA, "Tardanza", "tard", ":material/schedule:", {}), (cols[3], FALTA, "Falta", "falt", ":material/cancel:", {})]:
                            if col.button(lbl, key=f"{pref}_{al['id']}", use_container_width=True, icon=ic, **kw): _ok_rerun(*registrar_asistencia_manual_pasada(al["dni"], fecha_str, est, usuario, f"Registro tardío ({lbl})"))
    with tabs[1]:
        st.warning("Elimina PERMANENTEMENTE asistencias antiguas para reducir el peso del archivo en R2.", icon=":material/warning:")
        with st.container(border=True):
            meses = st.slider("Mantener asistencias de los últimos (meses):", 3, 12, 6, key="slider_meses")
            st.caption(f"Se borrarán registros anteriores a **{meses} meses**.")
            if confirmar_accion("limpiar_bd", "Eliminar y Compactar Base de Datos", "Entiendo que esta acción borra datos y no se puede deshacer.", icon=":material/delete_sweep:"):
                with st.spinner("Compactando base de datos..."):
                    try:
                        ba, bt, fl = limpiar_asistencias_antiguas(meses_a_mantener=meses)
                        if ba == 0 and bt == 0: st.info("No hay registros tan antiguos para borrar.", icon=":material/info:")
                        else: st.success(f"Limpieza exitosa: {ba} asistencias y {bt} tardanzas anteriores al {fl} eliminadas.", icon=":material/check_circle:")
                    except Exception as e: st.error(f"Error al limpiar: {e}", icon=":material/error:")
    with tabs[2]: _contenido_usuarios(usuario)
    with tabs[3]: _contenido_backup(usuario)
    with tabs[4]: _contenido_auditoria(usuario)
def _aplicar_just_prev(cur, idal, fecha, tipo):
    cur.execute("SELECT id FROM justificaciones_previas WHERE alumno_id=? AND fecha_objetivo=? AND tipo=? AND aplicada=0", (idal, to_date(fecha), tipo)); f = cur.fetchone()
    if f: cur.execute("UPDATE justificaciones_previas SET aplicada=1 WHERE id=?", (f["id"],)); return True
    return False
def hay_permiso_activo(idal, fecha): return _cur_one("SELECT id FROM permisos WHERE alumno_id=? AND activo=1 AND fecha_inicio<=? AND fecha_fin>=? LIMIT 1", (idal, to_date(fecha), to_date(fecha))) is not None
def _puede_justificar(fecha_objetivo_str, tipo_asistencia=None, ventana_id=None):
    try: f_obj = datetime.strptime(fecha_objetivo_str, "%Y-%m-%d").date()
    except (ValueError, TypeError): return False, "Fecha invalida."
    if tipo_asistencia and tipo_asistencia != FALTA: return False, "Solo se pueden justificar FALTAS."
    diff = (ahora().date() - f_obj).days
    if diff > 0: return False, "Ya paso la ventana."
    if diff < -2: return False, "Solo se puede justificar hasta pasado mañana."
    if diff == 0 and ventana_id is not None:
        v = _cur_one("SELECT hora_apertura,hora_cierre FROM ventanas WHERE id=?", (ventana_id,))
        if v and not (fmt_time(v["hora_apertura"]) <= hora_corta() <= fmt_time(v["hora_cierre"])): return False, "La ventana ya esta cerrada."
    return True, ""
def crear_justificacion_previa(idal, fecha_obj, tipo, motivo, usuario):
    if tipo != FALTA: return False, "Solo se pueden registrar justificaciones para FALTAS."
    ok, msg = _puede_justificar(fecha_obj, tipo_asistencia=FALTA)
    if not ok: return False, msg
    if not motivo or not motivo.strip(): return False, "El motivo es obligatorio."
    with cursor() as (con, cur):
        cur.execute("SELECT id FROM justificaciones_previas WHERE alumno_id=? AND fecha_objetivo=?", (idal, to_date(fecha_obj)))
        if cur.fetchone(): return False, "Ya existe una justificacion para ese alumno en esa fecha."
        cur.execute('INSERT INTO justificaciones_previas(alumno_id,fecha_objetivo,tipo,motivo,creado_por,"timestamp",aplicada) VALUES(?,?,?,?,?,?,0)', (idal, to_date(fecha_obj), FALTA, motivo.strip(), usuario["usuario"], timestamp_str()))
    auditar(usuario["usuario"], f"Creo justificacion previa {fecha_obj} id={idal}", tb="justificaciones_previas", rid=idal); return True, "Justificacion registrada."
def crear_permiso(idal, fi, ff, motivo, usuario):
    try: fi_d, ff_d = datetime.strptime(fi, "%Y-%m-%d").date(), datetime.strptime(ff, "%Y-%m-%d").date()
    except (ValueError, TypeError): return False, "Fechas invalidas."
    if fi_d < ahora().date() + timedelta(days=1): return False, "El permiso solo puede empezar desde mañana en adelante."
    if ff_d < fi_d: return False, "La fecha fin no puede ser anterior a la fecha inicio."
    if (ff_d - fi_d).days + 1 > MAX_DIAS_PERMISO: return False, f"El permiso no puede exceder {MAX_DIAS_PERMISO} dias."
    if not motivo or not motivo.strip(): return False, "El motivo es obligatorio."
    with cursor() as (con, cur):
        cur.execute("SELECT id FROM permisos WHERE alumno_id=? AND activo=1 AND NOT (fecha_fin < ? OR fecha_inicio > ?)", (idal, to_date(fi_d), to_date(ff_d)))
        if cur.fetchone(): return False, "El alumno ya tiene un permiso que se solapa con esas fechas."
        per = obtener_periodo_activo(); cur.execute('INSERT INTO permisos(alumno_id,fecha_inicio,fecha_fin,motivo,creado_por,"timestamp",activo,periodo_id) VALUES(?,?,?,?,?,?,1,?)', (idal, to_date(fi_d), to_date(ff_d), motivo.strip(), usuario["usuario"], timestamp_str(), per["id"] if per else None))
    auditar(usuario["usuario"], f"Creo permiso {fi} a {ff} id={idal}", tb="permisos", rid=idal); return True, f"Permiso registrado del {fi} al {ff}."
def eliminar_permiso(id_permiso, usuario, motivo_eliminacion=""):
    with cursor() as (con, cur):
        cur.execute("SELECT p.id,p.alumno_id,p.fecha_inicio,p.fecha_fin,COALESCE(p.motivo,'') AS motivo,p.periodo_id,a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno FROM permisos p JOIN alumnos a ON p.alumno_id=a.id WHERE p.id=? AND p.activo=1", (id_permiso,))
        perm = cur.fetchone()
        if not perm: return False, "Permiso no encontrado o ya estaba anulado."
        cur.execute("SELECT COUNT(*) AS n FROM asistencias WHERE alumno_id=? AND fecha BETWEEN ? AND ? AND estado='Permiso'", (perm["alumno_id"], perm["fecha_inicio"], perm["fecha_fin"]))
        if (cur.fetchone()["n"] or 0) > 0: return False, "Este permiso ya fue aplicado y no se puede anular. Solo se pueden anular permisos pendientes (futuros)."
        cur.execute("UPDATE permisos SET activo=0 WHERE id=?", (id_permiso,))
    extra = f" | Motivo: {motivo_eliminacion.strip()}" if motivo_eliminacion.strip() else ""
    auditar(usuario["usuario"], f"Anulo permiso id={id_permiso} de {perm['alumno']} (DNI {perm['dni']}, del {fmt_date(perm['fecha_inicio'])} al {fmt_date(perm['fecha_fin'])}){extra}", tb="permisos", rid=id_permiso); return True, f"Permiso de {perm['alumno']} anulado."
def _fetch_jp(cur, id_just): cur.execute("SELECT jp.id,jp.alumno_id,jp.fecha_objetivo,jp.tipo,COALESCE(jp.motivo,'') AS motivo,jp.aplicada,a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno FROM justificaciones_previas jp JOIN alumnos a ON jp.alumno_id=a.id WHERE jp.id=?", (id_just,)); return cur.fetchone()
def anular_justificacion_previa(id_just, usuario, motivo_anulacion=""):
    with cursor() as (con, cur):
        just = _fetch_jp(cur, id_just)
        if not just: return False, "Justificacion previa no encontrada."
        if just["aplicada"] == -1: return False, "Esta justificacion previa ya estaba anulada."
        if just["aplicada"] == 1: return False, "Esta justificacion ya fue aplicada y no se puede anular. Solo se pueden anular justificaciones pendientes."
        cur.execute("UPDATE justificaciones_previas SET aplicada=-1 WHERE id=?", (id_just,))
    extra = f" | Motivo: {motivo_anulacion.strip()}" if motivo_anulacion.strip() else ""
    auditar(usuario["usuario"], f"Anulo justificacion previa id={id_just} de {just['alumno']} (DNI {just['dni']}, fecha objetivo {fmt_date(just['fecha_objetivo'])}){extra}", tb="justificaciones_previas", rid=id_just); return True, f"Justificacion previa de {just['alumno']} anulada."
def reactivar_justificacion_previa(id_just, usuario, motivo_nuevo=""):
    with cursor() as (con, cur):
        just = _fetch_jp(cur, id_just)
        if not just: return False, "Justificacion previa no encontrada."
        if just["aplicada"] != -1: return False, "Esta justificacion no esta anulada."
        cur.execute("UPDATE justificaciones_previas SET aplicada=0,motivo=? WHERE id=?", (motivo_nuevo.strip() if motivo_nuevo and motivo_nuevo.strip() else just["motivo"], id_just))
    auditar(usuario["usuario"], f"Reactivo justificacion previa id={id_just} de {just['alumno']}", tb="justificaciones_previas", rid=id_just); return True, f"Justificacion de {just['alumno']} reactivada (pendiente)."
FALTAS_DS_021 = {
    "Leve": [("6.7/6.10", "Presentación personal, higiene o uso incorrecto del uniforme escolar"), ("6.7-CAB", "Cabello desordenado, sin recorte reglamentario, pintado o falta de afeitado (varones)"), ("6.7-ACC", "Uso de maquillaje, aretes, piercings, anillos, cadenas, pulseras o falda sobre la rodilla (IIEE pública)"), ("7.3.1.d-L", "Tardanza injustificada dentro del límite bimestral (hasta 3 tardanzas)"), ("7.2.a", "Incumplimiento leve de normas de convivencia del Reglamento Interno sin daño a integridad ni bienes")],
    "Grave": [("7.3.1.a", "Daño a la propiedad escolar (deteriorar, ensuciar o uso indebido sin vandalismo grave)"), ("7.3.1.b", "Reincidencia en faltas leves (3 o más faltas leves registradas e informadas en el año escolar)"), ("7.3.1.c", "Uso indebido de teléfonos móviles, smartwatch, tablets, audífonos o lentes con cámara sin autorización"), ("7.3.1.d", "Tardanza reiterada sin causa justificada (más de 3 tardanzas injustificadas en el mismo bimestre)"), ("7.3.1.e", "Agresión física leve sin lesión ni atención médica, o agresión psicológica entre estudiantes"), ("7.3.1.f", "Posesión o consumo de sustancias prohibidas (drogas, alcohol, tabaco, vape o medicamentos sin receta)"), ("7.3.1.g", "Presentación de justificativos simples adulterados (firma o contenido falso no oficial)"), ("7.3.1.h", "Conductas que vulneran la intimidad, dignidad o integridad (amenaza, humillación o divulgación)"), ("7.3.1.i", "Condicionamiento o incitación a conductas peligrosas, humillantes, retos o apuestas"), ("7.3.1.j", "Atentar directa o indirectamente contra la imagen institucional de la IIEE o sus miembros")],
    "Muy Grave": [("7.3.2.a", "Actos de odio o apología a la violencia (racista, xenófobo, homófobo o discriminatorio)"), ("7.3.2.b", "Actos de discriminación por condición, discapacidad, origen, lengua, cultura, religión o nivel socioeconómico"), ("7.3.2.c", "Actos de connotación sexual, acoso o violencia sexual (física, verbal, gestual o virtual)"), ("7.3.2.d", "Acoso escolar con afectación a la integridad (bullying, ciberbullying, exclusión o inducción a autolesión)"), ("7.3.2.e", "Alteración violenta del orden o la paz educativa (boicot, toma de instalaciones, interrupción masiva)"), ("7.3.2.f", "Daño intencional, sabotaje o destrucción grave de infraestructura, laboratorios o ciberseguridad"), ("7.3.2.g", "Extorsión, coacción o cobro ilegal de cupos, ritos de iniciación o amenazas"), ("7.3.2.h", "Falsa denuncia, difamación u obstrucción de la labor docente con pruebas falsas"), ("7.3.2.i", "Falsificación o alteración de documentos oficiales o públicos (certificados o constancias)"), ("7.3.2.j", "Difusión no autorizada de información privada o datos personales sensibles (Ley 29733)"), ("7.3.2.k", "Fraude en evaluaciones mediante medios físicos o tecnológicos (sustracción, hackeo o suplantación)"), ("7.3.2.l", "Organización o captación para actividades delictivas, pandillaje o juegos de apuestas"), ("7.3.2.m", "Promoción, facilitación o comercialización de sustancias prohibidas dentro o fuera de la IIEE"), ("7.3.2.n", "Portar, exhibir, almacenar o usar armas de fuego, armas blancas, réplicas u objetos punzocortantes"), ("7.3.2.o", "Suplantación de identidad en redes sociales o plataformas con fines de hostigamiento o fraude"), ("7.3.2.p", "Tenencia, fabricación o uso de artefactos incendiarios, químicos o explosivos"), ("7.3.2.q", "Vulneración a la intimidad mediante TIC (grabar o fotografiar en baños/vestuarios y difundirlo)"), ("7.3.2.r", "Hurto o robo de bienes patrimoniales de la IIEE o de miembros de la comunidad educativa")],
}
MEDIDAS_CORRECTIVAS_DS = ["Amonestación verbal (Num. 8.3.1.a)", "Disposición de reparación del daño causado (Num. 8.3.1.b)", "Restricción temporal de recreación o extracurriculares bajo supervisión (Num. 8.3.1.c)", "Separación temporal del aula con permanencia en la IIEE y tareas pedagógicas (Num. 8.3.1.d)"]
def _asegurar_schema_toe():
    with cursor() as (con, cur):
        for ddl in [
            """CREATE TABLE IF NOT EXISTS incidencias(id INTEGER PRIMARY KEY AUTOINCREMENT,alumno_id INTEGER NOT NULL,periodo_id INTEGER,fecha TEXT NOT NULL,hora TEXT NOT NULL,lugar TEXT,gravedad TEXT NOT NULL,codigo_ds TEXT NOT NULL,tipificacion TEXT NOT NULL,descripcion_objetiva TEXT NOT NULL,testigos TEXT,accion_inmediata TEXT,medida_tipo TEXT,medida_detalle TEXT,version_estudiante TEXT,version_apoderado TEXT,descargo_en TEXT,duda_comite INTEGER DEFAULT 0,fecha_limite_comite TEXT,comite_resuelto INTEGER DEFAULT 0,es_reincidencia INTEGER DEFAULT 0,escalada_a_id INTEGER,incidencia_origen_ids TEXT,notificado_direccion INTEGER DEFAULT 0,notificado_direccion_en TEXT,plazo_24h_limite TEXT,comunicado_familia INTEGER DEFAULT 0,fecha_reunion_familia TEXT,acuerdos_familia TEXT,protocolo_violencia INTEGER DEFAULT 0,presunta_infraccion_penal INTEGER DEFAULT 0,comunicado_fiscalia_en TEXT,derivado_psicologia INTEGER DEFAULT 0,estado TEXT DEFAULT 'Abierta',registrado_por TEXT,resuelto_por TEXT,resuelto_en TEXT,created_at TEXT)""",
            """CREATE TABLE IF NOT EXISTS suspensiones(id INTEGER PRIMARY KEY AUTOINCREMENT,alumno_id INTEGER NOT NULL,periodo_id INTEGER,incidencia_id INTEGER,tipo TEXT NOT NULL,dias_habiles INTEGER DEFAULT 3,fecha_inicio TEXT NOT NULL,fecha_fin TEXT,motivo TEXT NOT NULL,activo INTEGER DEFAULT 1,notificado_familia INTEGER DEFAULT 0,notificado_ugel INTEGER DEFAULT 0,creado_por TEXT,levantado_por TEXT,levantado_en TEXT,motivo_levantamiento TEXT,created_at TEXT)""",
            """CREATE TABLE IF NOT EXISTS reconsideraciones(id INTEGER PRIMARY KEY AUTOINCREMENT,suspension_id INTEGER NOT NULL,alumno_id INTEGER NOT NULL,fecha_solicitud TEXT NOT NULL,fecha_limite_resolucion TEXT NOT NULL,solicitante TEXT,fundamento TEXT NOT NULL,estado TEXT DEFAULT 'Pendiente',resuelto_por TEXT,resolucion_detalle TEXT,resuelto_en TEXT)""",
            """CREATE TABLE IF NOT EXISTS sesiones(id INTEGER PRIMARY KEY AUTOINCREMENT,usuario_id INTEGER NOT NULL,token_hash TEXT NOT NULL UNIQUE,ua_hash TEXT,ip TEXT,creado_en INTEGER NOT NULL,ultimo_uso INTEGER NOT NULL,expira_en INTEGER NOT NULL,activo INTEGER DEFAULT 1)""",
            "CREATE INDEX IF NOT EXISTS idx_inc_al ON incidencias(alumno_id, periodo_id)", "CREATE INDEX IF NOT EXISTS idx_susp_al ON suspensiones(alumno_id, activo)",
            "CREATE INDEX IF NOT EXISTS idx_al_dni ON alumnos(dni, activo)", "CREATE INDEX IF NOT EXISTS idx_al_sec_act ON alumnos(seccion_id, activo)",
            "CREATE INDEX IF NOT EXISTS idx_asist_al_f_t ON asistencias(alumno_id, fecha, tipo)", "CREATE INDEX IF NOT EXISTS idx_asist_f_tipo ON asistencias(fecha, tipo, estado)",
            "CREATE INDEX IF NOT EXISTS idx_tard_al_f ON tardanzas(alumno_id, justificada, fecha)", "CREATE INDEX IF NOT EXISTS idx_bloq_al_act ON bloqueos(alumno_id, activo)",
            "CREATE INDEX IF NOT EXISTS idx_perm_al_act ON permisos(alumno_id, activo, fecha_inicio, fecha_fin)", "CREATE INDEX IF NOT EXISTS idx_jp_al_f ON justificaciones_previas(alumno_id, fecha_objetivo, aplicada)",
            "CREATE INDEX IF NOT EXISTS idx_ses_hash ON sesiones(token_hash, activo)", "CREATE INDEX IF NOT EXISTS idx_ses_uid ON sesiones(usuario_id, activo)",
        ]:
            try: cur.execute(ddl)
            except Exception: pass
@st.cache_data(ttl=300)
def _feriados_set():
    return {fmt_date(r["fecha"]) for r in _cur_all("SELECT fecha FROM dias_especiales WHERE activo=1 AND tipo='feriado'")}
def _sumar_dias_habiles(fecha_base_str, dias):
    d, feriados, contados = datetime.strptime(to_date(fecha_base_str), "%Y-%m-%d").date(), _feriados_set(), 0
    while contados < dias:
        d += timedelta(days=1)
        if d.weekday() < 5 and d.strftime("%Y-%m-%d") not in feriados: contados += 1
    return d.strftime("%Y-%m-%d")
@st.cache_data(ttl=60)
def _hay_suspensiones_temporales_activas():
    return _cur_one("SELECT 1 FROM suspensiones WHERE activo=1 AND tipo='Suspension Temporal' LIMIT 1") is not None
def _expirar_suspensiones_vencidas(idal=None, cur=None, force=False):
    if not _hay_suspensiones_temporales_activas():
        return
    now_ts = time.time()
    if not force and idal is None and (now_ts - _S["exp_last"]) < 60:
        return
    hoy = hoy_str()
    w = "alumno_id=? AND " if idal else ""
    p = (idal, hoy) if idal else (hoy,)
    sql_chk = f"SELECT 1 FROM suspensiones WHERE {w} activo=1 AND tipo='Suspension Temporal' AND fecha_fin IS NOT NULL AND fecha_fin<? LIMIT 1"
    sql_upd = f"UPDATE suspensiones SET activo=0,levantado_en=COALESCE(levantado_en,?),motivo_levantamiento=COALESCE(motivo_levantamiento,'Plazo cumplido') WHERE {w} activo=1 AND tipo='Suspension Temporal' AND fecha_fin IS NOT NULL AND fecha_fin<?"
    if cur is not None:
        if cur.execute(sql_chk, p).fetchone(): cur.execute(sql_upd, (timestamp_str(),) + p); _clr_susp()
    elif _cur_one(sql_chk, p):
        escribir(sql_upd, (timestamp_str(),) + p); _clr_susp()
    if idal is None:
        with _S["exp_lock"]: _S["exp_last"] = now_ts
def _sancion_activa_alumno(idal, expirar=True, cur=None):
    if expirar: _expirar_suspensiones_vencidas(idal, cur=cur)
    sql = "SELECT * FROM suspensiones WHERE alumno_id=? AND activo=1 ORDER BY CASE tipo WHEN 'Separacion Definitiva' THEN 1 WHEN 'Suspension Temporal' THEN 2 WHEN 'Matricula Condicional' THEN 3 ELSE 4 END, id DESC LIMIT 1"
    if cur is not None:
        r = cur.execute(sql, (idal,)).fetchone()
    else:
        r = _cur_one(sql, (idal,))
    return dict(r) if r else None
def _resumen_toe_alumno(idal, cur=None):
    def _run(c):
        _expirar_suspensiones_vencidas(idal, cur=c)
        p = obtener_periodo_activo(); pid = p["id"] if p else None; cp = "periodo_id=? AND " if pid else ""
        agg_i = c.execute(f"SELECT SUM(CASE WHEN {cp}gravedad='Leve' AND duda_comite=0 AND escalada_a_id IS NULL THEN 1 ELSE 0 END) AS leves_pend,SUM(CASE WHEN {cp}gravedad='Grave' AND duda_comite=0 AND escalada_a_id IS NULL THEN 1 ELSE 0 END) AS graves_pend,SUM(CASE WHEN {cp}gravedad='Leve' AND duda_comite=0 THEN 1 ELSE 0 END) AS tot_l,SUM(CASE WHEN {cp}gravedad='Grave' AND duda_comite=0 THEN 1 ELSE 0 END) AS tot_g,SUM(CASE WHEN {cp}gravedad='Muy Grave' AND duda_comite=0 THEN 1 ELSE 0 END) AS tot_mg,SUM(CASE WHEN duda_comite=1 AND comite_resuelto=0 THEN 1 ELSE 0 END) AS n_comite,SUM(CASE WHEN gravedad IN ('Grave','Muy Grave') AND notificado_direccion=0 THEN 1 ELSE 0 END) AS n_24h FROM incidencias WHERE alumno_id=? AND estado!='Anulada'", ((pid,)*5 + (idal,)) if pid else (idal,)).fetchone()
        rows_s = c.execute("SELECT * FROM suspensiones WHERE alumno_id=? ORDER BY id DESC", (idal,)).fetchall()
        n_susp, sanc_act, mat_cond, sep_def, best_prio = 0, None, None, None, 99
        prio = {"Separacion Definitiva": 1, "Suspension Temporal": 2, "Matricula Condicional": 3}
        for sr in rows_s:
            if sr["tipo"] == "Suspension Temporal" and (pid is None or sr["periodo_id"] == pid): n_susp += 1
            if sr["activo"] == 1:
                sd = dict(sr); pr = prio.get(sd["tipo"], 4)
                if pr < best_prio: best_prio, sanc_act = pr, sd
                if sd["tipo"] == "Matricula Condicional" and mat_cond is None: mat_cond = sd
                if sd["tipo"] == "Separacion Definitiva" and sep_def is None: sep_def = sd
        return {"leves_pend": (agg_i["leves_pend"] or 0) if agg_i else 0, "graves_pend": (agg_i["graves_pend"] or 0) if agg_i else 0, "total_leves": (agg_i["tot_l"] or 0) if agg_i else 0, "total_graves": (agg_i["tot_g"] or 0) if agg_i else 0, "total_muy_graves": (agg_i["tot_mg"] or 0) if agg_i else 0, "total_suspensiones": n_susp, "pendientes_comite": (agg_i["n_comite"] or 0) if agg_i else 0, "pendientes_24h": (agg_i["n_24h"] or 0) if agg_i else 0, "sancion_activa": sanc_act, "matricula_condicional": mat_cond, "separacion_definitiva": sep_def}
    if cur is not None: return _run(cur)
    with cursor() as (con, c): return _run(c)
def _est_toe_lbl(r_toe):
    return "SEPARACION DEFINITIVA" if r_toe["separacion_definitiva"] else ("SUSPENDIDO" if (r_toe["sancion_activa"] and r_toe["sancion_activa"]["tipo"] == "Suspension Temporal") else ("MATRICULA CONDICIONAL" if r_toe["matricula_condicional"] else "REGULAR"))
def _render_alertas_toe(alertas):
    for aler in alertas:
        (st.error if ("SUSPENSION" in aler or "SEPARACION" in aler) else st.warning)(aler, icon=":material/gavel:" if ("SUSPENSION" in aler or "SEPARACION" in aler) else ":material/warning:")
def _alertas_disciplinarias_qr(idal, r_toe=None):
    r = r_toe if r_toe is not None else _resumen_toe_alumno(idal)
    alertas = []
    if r["separacion_definitiva"]:
        alertas.append("SEPARACION DEFINITIVA ACTIVA (Num. 8.3.2.c) - Derivar a Direccion")
    elif r["sancion_activa"] and r["sancion_activa"]["tipo"] == "Suspension Temporal":
        sa = r["sancion_activa"]
        alertas.append(f"SUSPENSION TEMPORAL VIGENTE hasta {sa['fecha_fin']} ({sa['motivo']})")
    if r["matricula_condicional"]:
        alertas.append("MATRICULA CONDICIONAL ACTIVA (Num. 8.3.2.b) - Seguimiento estricto")
    if r["leves_pend"] == 2:
        alertas.append("ALERTA TOE: Acumula 2 faltas leves (a 1 falta leve de escala a Grave y Suspension de 3 dias)")
    if r["graves_pend"] == 2:
        alertas.append("ALERTA TOE: Acumula 2 faltas graves (a 1 falta grave de escala a Muy Grave)")
    if r["pendientes_24h"] > 0:
        alertas.append(f"PENDIENTE DIRECCION: {r['pendientes_24h']} falta(s) grave/muy grave por notificar/atender (plazo 24h)")
    if r["pendientes_comite"] > 0:
        alertas.append(f"COMITE BIENESTAR: {r['pendientes_comite']} caso(s) en evaluacion (sin suspension previa - Num. 7.2.b)")
    return alertas
def _emitir_suspension_tx(cur, idal, pid, inc_id, tipo, dias, motivo, usuario):
    hoy, ts = hoy_str(), timestamp_str()
    ff = _sumar_dias_habiles(hoy, max(1, min(int(dias), 3))) if tipo == "Suspension Temporal" else None
    cur.execute("INSERT INTO suspensiones(alumno_id,periodo_id,incidencia_id,tipo,dias_habiles,fecha_inicio,fecha_fin,motivo,activo,creado_por,created_at) VALUES(?,?,?,?,?,?,?,?,1,?,?)", (idal, pid, inc_id, tipo, dias if tipo == "Suspension Temporal" else 0, hoy, ff, motivo, usuario["usuario"], ts))
    sid = cur.lastrowid
    mensajes = []
    if tipo == "Suspension Temporal":
        mensajes.append(f"Suspension temporal automatica de {dias} dias habiles hasta {ff} (Num. 8.3.2.a)")
        w_p = "AND periodo_id=?" if pid else ""
        args_s = (idal, pid) if pid else (idal,)
        n_susp = cur.execute(f"SELECT COUNT(*) AS n FROM suspensiones WHERE alumno_id=? {w_p} AND tipo='Suspension Temporal'", args_s).fetchone()["n"]
        if n_susp == 2:
            ya_mc = cur.execute("SELECT id FROM suspensiones WHERE alumno_id=? AND activo=1 AND tipo='Matricula Condicional' LIMIT 1", (idal,)).fetchone()
            if not ya_mc:
                cur.execute("INSERT INTO suspensiones(alumno_id,periodo_id,incidencia_id,tipo,dias_habiles,fecha_inicio,motivo,activo,creado_por,created_at) VALUES(?,?,?,?,0,?,?,1,?,?)", (idal, pid, inc_id, "Matricula Condicional", hoy, "Acumulacion de 2 suspensiones en el año escolar (Num. 8.3.2.b)", usuario["usuario"], ts))
                mensajes.append("MATRICULA CONDICIONAL activada automaticamente por acumular 2 suspensiones (Num. 8.3.2.b)")
        elif n_susp >= 3:
            mensajes.append("ALERTA CRITICA (Num. 8.3.2.c): Alcanzo 3 suspensiones en el año escolar - Evaluar Separacion Definitiva en Direccion")
    return sid, mensajes
def _aplicar_escalamiento_tx(cur, idal, pid, inc_id, gravedad, codigo_ds, tipificacion, usuario):
    hoy, hc, ts = hoy_str(), hora_corta(), timestamp_str()
    w_p, args = ("AND periodo_id=?" if pid else ""), ((idal, pid) if pid else (idal,))
    avisos, es_dir = [], usuario["rol"] in ("Admin", "Direccion")
    def _check_graves():
        rows_g = cur.execute(f"SELECT id FROM incidencias WHERE alumno_id=? {w_p} AND gravedad='Grave' AND duda_comite=0 AND escalada_a_id IS NULL AND estado!='Anulada' ORDER BY id ASC", args).fetchall()
        if len(rows_g) >= 3:
            ids_g3 = [r["id"] for r in rows_g[:3]]
            cur.execute("""INSERT INTO incidencias(alumno_id,periodo_id,fecha,hora,lugar,gravedad,codigo_ds,tipificacion,descripcion_objetiva,accion_inmediata,medida_tipo,medida_detalle,es_reincidencia,incidencia_origen_ids,notificado_direccion,plazo_24h_limite,estado,registrado_por,created_at)
                VALUES(?,?,?,?,?,'Muy Grave','REIT-G3',?,?,?,?,?,1,?,0,?,'Abierta',?,?)""",
                (idal, pid, hoy, hc, "Institución Educativa", "Reiteración sistemática de faltas graves (3 faltas graves acumuladas)",
                 f"Escalamiento automático por acumulación de 3 faltas graves (IDs: {','.join(map(str, ids_g3))}).",
                 "Derivación inmediata a Dirección y Comité de Gestión del Bienestar", "Sancionadora",
                 "Evaluación de Separación Definitiva / Matrícula Condicional por Dirección (Num. 8.3.2.c)",
                 ",".join(map(str, ids_g3)), to_ts(ahora() + timedelta(hours=24)), usuario["usuario"], ts))
            cur.execute(f"UPDATE incidencias SET escalada_a_id=? WHERE id IN ({','.join('?'*len(ids_g3))})", [cur.lastrowid] + ids_g3)
            avisos.append("3 faltas graves acumuladas -> Escalo automaticamente a FALTA MUY GRAVE")
    if gravedad == "Leve":
        rows_l = cur.execute(f"SELECT id FROM incidencias WHERE alumno_id=? {w_p} AND gravedad='Leve' AND duda_comite=0 AND escalada_a_id IS NULL AND estado!='Anulada' ORDER BY id ASC", args).fetchall()
        if len(rows_l) >= 3:
            ids_3 = [r["id"] for r in rows_l[:3]]
            cur.execute("""INSERT INTO incidencias(alumno_id,periodo_id,fecha,hora,lugar,gravedad,codigo_ds,tipificacion,descripcion_objetiva,accion_inmediata,medida_tipo,medida_detalle,es_reincidencia,incidencia_origen_ids,notificado_direccion,notificado_direccion_en,plazo_24h_limite,estado,registrado_por,created_at)
                VALUES(?,?,?,?,?,'Grave','7.3.1.b',?,?,?,?,?,1,?,?,?,?, 'Con Medida',?,?)""",
                (idal, pid, hoy, hc, "Institución Educativa", "Reincidencia en faltas leves (3 o más faltas leves en el año escolar - Num. 7.3.1.b)",
                 f"Escalamiento automático por acumulación de 3 faltas leves (IDs: {','.join(map(str, ids_3))}).",
                 "Comunicación a Dirección y familia (Num. 9.1.b)", "Sancionadora", "Suspensión temporal automática de 3 días hábiles (Num. 8.3.2.a)",
                 ",".join(map(str, ids_3)), 1 if es_dir else 0, ts if es_dir else None, to_ts(ahora() + timedelta(hours=24)), usuario["usuario"], ts))
            grave_id = cur.lastrowid
            cur.execute(f"UPDATE incidencias SET escalada_a_id=? WHERE id IN ({','.join('?'*len(ids_3))})", [grave_id] + ids_3)
            _, msgs_s = _emitir_suspension_tx(cur, idal, pid, grave_id, "Suspension Temporal", 3, "Reincidencia en 3 faltas leves (Num. 7.3.1.b / 8.3.2.a)", usuario)
            avisos.append("3 faltas leves acumuladas -> Escalo automaticamente a FALTA GRAVE (7.3.1.b)"); avisos.extend(msgs_s); _check_graves()
    elif gravedad == "Grave":
        _, msgs_s = _emitir_suspension_tx(cur, idal, pid, inc_id, "Suspension Temporal", 3, f"Falta grave ({codigo_ds}): {tipificacion}", usuario)
        avisos.extend(msgs_s); _check_graves()
    elif gravedad == "Muy Grave":
        _, msgs_s = _emitir_suspension_tx(cur, idal, pid, inc_id, "Suspension Temporal", 3, f"Falta muy grave ({codigo_ds}): {tipificacion}", usuario)
        avisos.extend(msgs_s); avisos.append("Falta MUY GRAVE registrada: Direccion debe evaluar medidas de proteccion, protocolo violencia/penal y eventual Separacion Definitiva (Num. 8.3.2.c)")
    return avisos
def registrar_incidencia(idal, gravedad, codigo_ds, tipificacion, desc, lugar, testigos, accion_inm, medida_detalle, usuario, duda_comite=False, proc_violencia=False, inf_penal=False, der_psico=False, version_est="", version_apo=""):
    if not (desc or "").strip(): return False, "La descripción objetiva de los hechos es obligatoria (Num. 8.2).", None, []
    p = obtener_periodo_activo(); pid = p["id"] if p else None
    hoy, hc, ts, es_dir = hoy_str(), hora_corta(), timestamp_str(), usuario["rol"] in ("Admin", "Direccion")
    f_lim_com = _sumar_dias_habiles(hoy, 3) if duda_comite else None
    med_tipo = "En Evaluacion Comite" if duda_comite else ("Correctiva" if gravedad == "Leve" else "Sancionadora")
    est_inc = "En Evaluacion Comite" if duda_comite else ("Con Medida" if (gravedad == "Leve" or es_dir) else "Abierta")
    not_dir = 1 if (gravedad == "Leve" or es_dir) else 0
    with cursor() as (con, cur):
        cur.execute("INSERT INTO incidencias(alumno_id,periodo_id,fecha,hora,lugar,gravedad,codigo_ds,tipificacion,descripcion_objetiva,testigos,accion_inmediata,medida_tipo,medida_detalle,version_estudiante,version_apoderado,descargo_en,duda_comite,fecha_limite_comite,notificado_direccion,notificado_direccion_en,plazo_24h_limite,protocolo_violencia,presunta_infraccion_penal,derivado_psicologia,estado,registrado_por,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (idal, pid, hoy, hc, (lugar or "").strip() or "IIEE", gravedad, codigo_ds, tipificacion, desc.strip(), (testigos or "").strip(), (accion_inm or "").strip(), med_tipo, (medida_detalle or "").strip(), (version_est or "").strip(), (version_apo or "").strip(), ts if (version_est or version_apo) else None, 1 if duda_comite else 0, f_lim_com, not_dir, ts if not_dir else None, to_ts(ahora() + timedelta(hours=24)) if gravedad in ("Grave", "Muy Grave") else None, 1 if proc_violencia else 0, 1 if inf_penal else 0, 1 if der_psico else 0, est_inc, usuario["usuario"], ts))
        inc_id = cur.lastrowid
        avisos = [f"Derivado al Comite de Gestion del Bienestar (plazo 3 dias habiles hasta {f_lim_com}). Prohibido suspender mientras evalua (Num. 7.2.b)."] if duda_comite else _aplicar_escalamiento_tx(cur, idal, pid, inc_id, gravedad, codigo_ds, tipificacion, usuario)
        _auditar_tx(cur, usuario["usuario"], f"Registro incidencia {gravedad} ({codigo_ds}) alumno_id={idal}", tb="incidencias", rid=inc_id)
    _clr_susp(); _backup_r2("tras incidencia", True)
    return True, f"Incidencia #{inc_id} registrada.", inc_id, avisos
def resolver_duda_comite(inc_id, gravedad_final, codigo_ds, tipificacion, medida_det, usuario):
    if not _es_rol(usuario, "Admin", "Direccion"): return False, "Solo Dirección/Comité dirime casos.", []
    with cursor() as (con, cur):
        row = cur.execute("SELECT * FROM incidencias WHERE id=?", (inc_id,)).fetchone()
        if not row: return False, "Incidencia no encontrada.", []
        ts = timestamp_str()
        cur.execute("UPDATE incidencias SET gravedad=?,codigo_ds=?,tipificacion=?,duda_comite=0,comite_resuelto=1,medida_tipo=?,medida_detalle=?,estado='Con Medida',notificado_direccion=1,notificado_direccion_en=COALESCE(notificado_direccion_en,?),resuelto_por=?,resuelto_en=? WHERE id=?",
            (gravedad_final, codigo_ds, tipificacion, "Correctiva" if gravedad_final == "Leve" else "Sancionadora", medida_det, ts, usuario["usuario"], ts, inc_id))
        avisos = _aplicar_escalamiento_tx(cur, row["alumno_id"], row["periodo_id"], inc_id, gravedad_final, codigo_ds, tipificacion, usuario)
        _auditar_tx(cur, usuario["usuario"], f"Comite dirimio incidencia id={inc_id} -> {gravedad_final}", tb="incidencias", rid=inc_id)
    _clr_susp(); return True, f"Comité resolvió como falta {gravedad_final}.", avisos
def guardar_descargo_incidencia(inc_id, version_est, version_apo, usuario):
    escribir("UPDATE incidencias SET version_estudiante=?,version_apoderado=?,descargo_en=? WHERE id=?", ((version_est or "").strip(), (version_apo or "").strip(), timestamp_str(), inc_id))
    auditar(usuario["usuario"], f"Registro version/descargo incidencia id={inc_id}", tb="incidencias", rid=inc_id)
    return True, "Versión/descargo registrado en el acta (Num. 8.2)."
def levantar_suspension(susp_id, usuario, motivo):
    if not _es_rol(usuario, "Admin", "Direccion"): return False, "Sin permisos."
    if not (motivo or "").strip(): return False, "El motivo es obligatorio."
    escribir("UPDATE suspensiones SET activo=0,levantado_por=?,levantado_en=?,motivo_levantamiento=? WHERE id=?", (usuario["usuario"], timestamp_str(), motivo.strip(), susp_id))
    _clr_susp(); auditar(usuario["usuario"], f"Levanto sancion id={susp_id}: {motivo.strip()}", tb="suspensiones", rid=susp_id)
    return True, "Medida actualizada/levantada."
def emitir_separacion_definitiva(idal, inc_id, motivo, usuario, notif_ugel=False):
    if not _es_rol(usuario, "Admin", "Direccion"): return False, "Solo Dirección puede emitir Separación Definitiva (Num. 6.1 / IX.b)."
    if not (motivo or "").strip(): return False, "Sustenta el motivo de la separación definitiva."
    p = obtener_periodo_activo(); pid = p["id"] if p else None
    with cursor() as (con, cur):
        cur.execute("INSERT INTO suspensiones(alumno_id,periodo_id,incidencia_id,tipo,dias_habiles,fecha_inicio,motivo,activo,notificado_ugel,creado_por,created_at) VALUES(?,?,?,'Separacion Definitiva',0,?,?,1,?,?,?)",
            (idal, pid, inc_id, hoy_str(), motivo.strip(), 1 if notif_ugel else 0, usuario["usuario"], timestamp_str()))
        _auditar_tx(cur, usuario["usuario"], f"Emitio Separacion Definitiva alumno_id={idal}", tb="suspensiones", rid=idal)
    _clr_susp()
    return True, "Separación Definitiva registrada. Recuerda comunicar a la familia y UGEL (Num. 8.3.2.c) y respetar el plazo de 3 días hábiles para reconsideración (Num. 9.2)."
def registrar_reconsideracion(susp_id, idal, solicitante, fundamento, usuario):
    if not (fundamento or "").strip(): return False, "El fundamento de la reconsideración es obligatorio."
    hoy = hoy_str(); f_lim = _sumar_dias_habiles(hoy, 5)
    escribir("INSERT INTO reconsideraciones(suspension_id,alumno_id,fecha_solicitud,fecha_limite_resolucion,solicitante,fundamento,estado) VALUES(?,?,?,?,?,?,'Pendiente')", (susp_id, idal, hoy, f_lim, (solicitante or "Padre/Apoderado").strip(), fundamento.strip()))
    auditar(usuario["usuario"], f"Registro reconsideracion suspension_id={susp_id}", tb="reconsideraciones", rid=susp_id)
    return True, f"Reconsideración registrada. Plazo máximo de resolución (Director + Comité): {f_lim} (5 días hábiles - Num. 9.2)."
def resolver_reconsideracion(rec_id, fundada, detalle, usuario):
    if not _es_rol(usuario, "Admin", "Direccion"): return False, "Solo Dirección resuelve reconsideraciones."
    if not (detalle or "").strip(): return False, "Debes ingresar el sustento de la resolución."
    est = "Fundada (Revocada)" if fundada else "Infundada (Confirmada)"
    with cursor() as (con, cur):
        rec = cur.execute("SELECT * FROM reconsideraciones WHERE id=?", (rec_id,)).fetchone()
        if not rec: return False, "Reconsideración no encontrada."
        cur.execute("UPDATE reconsideraciones SET estado=?,resuelto_por=?,resolucion_detalle=?,resuelto_en=? WHERE id=?", (est, usuario["usuario"], detalle.strip(), timestamp_str(), rec_id))
        if fundada: cur.execute("UPDATE suspensiones SET activo=0,levantado_por=?,levantado_en=?,motivo_levantamiento=? WHERE id=?", (usuario["usuario"], timestamp_str(), f"Reconsideracion fundada: {detalle.strip()}", rec["suspension_id"]))
        _auditar_tx(cur, usuario["usuario"], f"Resolvio reconsideracion id={rec_id} -> {est}", tb="reconsideraciones", rid=rec_id)
    if fundada: _clr_susp()
    return True, f"Reconsideración resuelta como: {est}."
def _url_whatsapp_toe(al, inc):
    tel = re.sub(r"\D", "", str(al.get("telefono_apoderado") or ""))
    if not tel: return None
    if len(tel) == 9: tel = "51" + tel
    from urllib.parse import quote
    nom = _nombre_completo(al)
    if inc["gravedad"] == "Leve":
        txt = f"I.E. Yarinacocha - TOE: Sr(a). apoderado de {nom} ({al['grado']} {al['seccion']}), se comunica formalmente (D.S. 021-2026-MINEDU Num. 9.1.a) una falta leve registrada el {inc['fecha']} ({inc['tipificacion']}). Medida aplicada: {inc.get('medida_detalle') or 'Amonestación formativa'}."
    else:
        txt = f"I.E. Yarinacocha - Dirección / TOE: Sr(a). apoderado de {nom} ({al['grado']} {al['seccion']}), se le comunica formalmente (D.S. 021-2026-MINEDU Num. 9.1.b) la ocurrencia de una falta {inc['gravedad'].upper()} el {inc['fecha']} ({inc['tipificacion']}). Se convoca con carácter urgente a reunión en Dirección para informar los hechos, recibir descargos y establecer compromisos."
    return f"https://wa.me/{tel}?text={quote(txt)}"
@st.cache_data(ttl=300, max_entries=128)
def _generar_acta_incidencia_pdf_cached(inc_id, estado, descargo_en, medida_detalle):
    from reportlab.lib import colors; from reportlab.lib.pagesizes import A4; from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle; from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle; from reportlab.lib.units import cm
    inc = _cur_one("SELECT * FROM incidencias WHERE id=?", (inc_id,))
    if not inc: return None
    inc = dict(inc); al = _get_al(inc["alumno_id"])
    if not al: return None
    buf = BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=2*cm, leftMargin=2*cm, topMargin=2*cm, bottomMargin=2.5*cm); est = getSampleStyleSheet()
    e_tit, e_sub = ParagraphStyle('TitActa', parent=est['Heading1'], fontSize=15, textColor=colors.HexColor('#C4562A'), fontName='Helvetica-Bold'), ParagraphStyle('SubActa', parent=est['Normal'], fontSize=9, textColor=colors.HexColor('#555555'))
    e_lbl, e_txt = ParagraphStyle('LblActa', parent=est['Normal'], fontSize=9, fontName='Helvetica-Bold', textColor=colors.HexColor('#333333')), ParagraphStyle('TxtActa', parent=est['Normal'], fontSize=9, leading=13)
    nom = _nombre_completo(al)
    el = [
        _cabecera_pdf("<b>ACTA FORMAL DE REGISTRO DE INCIDENTE ESCOLAR</b><br/><font size='9'>D.S. N° 021-2026-MINEDU — Numeral 8.2</font>", e_tit),
        Paragraph(f"Registro N° {_esc(inc['id'])} | Emitido: {ahora().strftime('%Y-%m-%d %H:%M:%S')} | Responsable: {_esc(inc.get('registrado_por') or '-')}", e_sub),
        Spacer(1, 12),
    ]
    t_info = Table([
        [Paragraph("Estudiante:", e_lbl), Paragraph(f"{_esc(nom)} (DNI: {_esc(al['dni'])})", e_txt)],
        [Paragraph("Grado / Sección:", e_lbl), Paragraph(f"{_esc(al['grado'])} {_esc(al['seccion'])} — Turno {_esc(al['turno'])}", e_txt)],
        [Paragraph("Apoderado:", e_lbl), Paragraph(f"{_esc(al.get('nombre_apoderado') or '-')} (Tel: {_esc(al.get('telefono_apoderado') or '-')})", e_txt)],
        [Paragraph("Fecha / Hora / Lugar:", e_lbl), Paragraph(f"{_esc(inc['fecha'])} | {_esc(inc['hora'])} | {_esc(inc.get('lugar') or 'IIEE')}", e_txt)],
        [Paragraph("Clasificación:", e_lbl), Paragraph(f"<b>{_esc(inc['gravedad'].upper())}</b> — Código {_esc(inc['codigo_ds'])}: {_esc(inc['tipificacion'])}", e_txt)],
    ], colWidths=[4.2*cm, 12.8*cm])
    t_info.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('GRID', (0, 0), (-1, -1), 0.4, colors.HexColor('#DDDDDD')), ('PADDING', (0, 0), (-1, -1), 5)]))
    el += [t_info, Spacer(1, 10)]
    for tit_sec, val_sec in [
        ("Descripción objetiva de los hechos (Num. 8.2):", inc.get("descripcion_objetiva") or "-"),
        ("Testigos:", inc.get("testigos") or "No consignados"),
        ("Intervención inmediata / contención (Num. 8.1):", inc.get("accion_inmediata") or "-"),
        ("Medida determinada (Num. 8.3):", f"{inc.get('medida_tipo') or '-'}: {inc.get('medida_detalle') or '-'}"),
        ("Versión del estudiante (Num. 8.2):", inc.get("version_estudiante") or "Pendiente / No consignada"),
        ("Versión del padre/madre/apoderado (Num. 8.2):", inc.get("version_apoderado") or "Pendiente / No consignada"),
    ]:
        el += [Paragraph(f"<b>{_esc(tit_sec)}</b>", e_lbl), Paragraph(_esc_br(val_sec), e_txt), Spacer(1, 6)]
    el += [Spacer(1, 24), Table([["_________________________", "_________________________", "_________________________"], ["Docente / Auxiliar", "Director / Comité Bienestar", "Padre / Madre / Apoderado"]], colWidths=[5.6*cm, 5.8*cm, 5.6*cm], style=[('ALIGN', (0, 0), (-1, -1), 'CENTER'), ('FONTSIZE', (0, 0), (-1, -1), 8)])]
    pie = _pdf_pie_cb(); doc.build(el, onFirstPage=pie, onLaterPages=pie); buf.seek(0); return buf.getvalue()
def generar_acta_incidencia_pdf(inc_id):
    row = _cur_one("SELECT estado,descargo_en,medida_detalle FROM incidencias WHERE id=?", (inc_id,))
    if not row: return None
    return _generar_acta_incidencia_pdf_cached(int(inc_id), row["estado"] or "", row["descargo_en"] or "", row["medida_detalle"] or "")
def registrar_entrada(dni, usuario, origen="qr"):
    dni = (dni or "").strip()
    if not re.fullmatch(r"\d{8}", dni): return False, "ERROR", "DNI invalido", {}
    fecha_str, fecha_d, ha = hoy_str(), hoy_date(), hora_corta()
    per = obtener_periodo_activo(); pid = per["id"] if per else None
    with cursor() as (con, cur):
        r_al = cur.execute("SELECT a.id,a.dni,a.nombres,a.apellido_paterno,a.apellido_materno,s.id AS seccion_id,s.nombre AS seccion,g.nombre AS grado,t.id AS turno_id,t.nombre AS turno FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE a.dni=? AND a.activo=1", (dni,)).fetchone()
        if not r_al: return False, "ERROR", "DNI no encontrado", {}
        al = dict(r_al)
        r_toe = _resumen_toe_alumno(al["id"], cur=cur)
        sanc, alertas_toe = r_toe["sancion_activa"], _alertas_disciplinarias_qr(al["id"], r_toe=r_toe)
        if sanc and sanc["tipo"] == "Separacion Definitiva":
            _auditar_tx(cur, usuario["usuario"], "Escaneo alumno con Separacion Definitiva DNI " + dni, tb="suspensiones", rid=al["id"])
            return False, "BLOQUEADO", _nombre_completo(al) + " | SEPARACION DEFINITIVA (Num. 8.3.2.c) - Derivar a Direccion", {"alumno": al, "motivo": sanc["motivo"], "es_sancion_disciplinaria": True, "sancion": sanc, "alerta_toe": alertas_toe}
        if sanc and sanc["tipo"] == "Suspension Temporal":
            _auditar_tx(cur, usuario["usuario"], "Escaneo alumno suspendido DNI " + dni, tb="suspensiones", rid=al["id"])
            return False, "BLOQUEADO", _nombre_completo(al) + f" | SUSPENDIDO hasta {sanc['fecha_fin']} ({sanc['motivo']}) - Retener y llevar a Direccion", {"alumno": al, "motivo": sanc["motivo"], "es_sancion_disciplinaria": True, "sancion": sanc, "alerta_toe": alertas_toe}
        r_blq = cur.execute("SELECT * FROM bloqueos WHERE alumno_id=? AND activo=1 ORDER BY id DESC LIMIT 1", (al["id"],)).fetchone()
        bloq = dict(r_blq) if r_blq else None
        if bloq:
            bloq["fecha_inicio"], bloq["fecha_fin"] = fmt_date(bloq.get("fecha_inicio")), fmt_ts(bloq.get("fecha_fin"))
            _auditar_tx(cur, usuario["usuario"], "Intento escaneo bloqueado DNI " + dni, tb="bloqueos", rid=al["id"])
            return False, "BLOQUEADO", _nombre_completo(al) + " | BLOQUEADO - retener y llevar a Direccion", {"alumno": al, "motivo": bloq["motivo"], "alerta_toe": alertas_toe}
        if _feriado_hoy_info(fecha_str) is not None: return False, "ERROR", "Hoy es feriado, no se registra", {}
        v = ventana_activa_para_alumno(al["turno_id"], fecha_str, al["seccion_id"])
        if not v: return False, "ERROR", _nombre_completo(al) + f" | Fuera de horario ({ha}). Ventana cerrada.", {"alumno": al, "alerta_toe": alertas_toe}
        permiso = cur.execute("SELECT 1 FROM permisos WHERE alumno_id=? AND activo=1 AND fecha_inicio<=? AND fecha_fin>=? LIMIT 1", (al["id"], fecha_d, fecha_d)).fetchone() is not None
        tipo_real = v["tipo"]
        if v.get("es_evento") and v["tipo"] == VENT_CLASES: tipo_real = VENT_CLASES if v.get("contar_como_clases") else TIPO_ASIST_EVENTO
        dia_id, ev_nombre = v.get("dia_especial_id"), v.get("evento_nombre")
        ex = cur.execute("SELECT id,estado FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo=?", (al["id"], fecha_d, tipo_real)).fetchone()
        if ex:
            if st.session_state.get("_psico_dni") == dni: _clr_psico()
            return False, "ERROR", _nombre_completo(al) + f" ya registro {tipo_real} hoy ({ex['estado']})", {"alumno": al, "alerta_toe": alertas_toe}
        if v["tipo"] == VENT_REF:
            try:
                cur.execute("INSERT INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,origen,periodo_id,dia_especial_id) VALUES(?,?,?,'reforzamiento',?,?,?,?,?,?)", (al["id"], fecha_d, v["id"], ha, REF_ASISTIO, 1 if permiso else 0, origen, pid, dia_id))
                if al["turno"] == "Tarde":
                    if not cur.execute("SELECT id FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo='clases'", (al["id"], fecha_d)).fetchone():
                        cur.execute("INSERT INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,origen,periodo_id,dia_especial_id) VALUES(?,?,NULL,'clases',?,'Puntual',?,?,?,?)", (al["id"], fecha_d, ha, 1 if permiso else 0, origen, pid, dia_id))
            except Exception as e:
                if "unique" in str(e).lower() or "duplicate" in str(e).lower(): return False, "ERROR", _nombre_completo(al) + " ya registro reforzamiento hoy", {}
                raise
            suf = " | Reforzamiento + Clases Puntual " if al["turno"] == "Tarde" else " | Asistio a reforzamiento "
            return True, "REFORZAMIENTO", _nombre_completo(al) + " | " + al["grado"] + " " + al["seccion"] + suf + ha, {"alumno": al, "evento_nombre": None, "alerta_toe": alertas_toe}
        if al["turno"] == "Tarde":
            if cur.execute("SELECT id,estado,hora FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo IN ('clases','evento')", (al["id"], fecha_d)).fetchone():
                return False, "ERROR", _nombre_completo(al) + " ya tiene registro hoy.", {"alumno": al, "alerta_toe": alertas_toe}
        r_desb = cur.execute("SELECT fecha_fin FROM bloqueos WHERE alumno_id=? AND activo=0 AND fecha_fin IS NOT NULL ORDER BY fecha_fin DESC LIMIT 1", (al["id"],)).fetchone()
        desde = r_desb["fecha_fin"] if r_desb else None
        reincidente = desde is not None
        limite = calcular_limite(reincidente)
        if desde is None:
            r_np = cur.execute("SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0 AND periodo_id=?", (al["id"], pid)).fetchone() if pid is not None else cur.execute("SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0", (al["id"],)).fetchone()
        else:
            desde_s = desde.strftime("%Y-%m-%d %H:%M:%S") if hasattr(desde, "strftime") else str(desde).strip()
            if len(desde_s) == 10: desde_s += " 23:59:59"
            desde_d = to_date(desde_s[:10])
            r_np = cur.execute('SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0 AND (fecha > ? OR (fecha = ? AND COALESCE("timestamp", \'\') > ?))', (al["id"], desde_d, desde_d, desde_s)).fetchone()
        n_previas = (r_np["n"] or 0) if r_np else 0
        if n_previas >= limite:
            cur.execute("INSERT INTO bloqueos(alumno_id,motivo,activo,fecha_inicio,creado_por,origen) VALUES(?,?,1,?,?,'automatico')", (al["id"], f"{n_previas} tardanza(s) acumulada(s) - reincidente={reincidente}", fecha_str, usuario["usuario"]))
            _auditar_tx(cur, usuario["usuario"], "Intento escaneo bloqueado DNI " + dni, tb="bloqueos", rid=al["id"])
            return False, "BLOQUEADO", _nombre_completo(al) + " | BLOQUEADO (alcanzó el limite de tardanzas) - retener", {"alumno": al, "motivo": "limite alcanzado", "alerta_toe": alertas_toe}
        if al["turno"] == "Mañana" and ha >= "08:00":
            if st.session_state.get("_psico_preguntar") and st.session_state.get("_psico_dni") == dni:
                st.session_state["_psico_preguntar"], st.session_state["_psico_dni"] = False, None
                estado_forzado = "Puntual" if st.session_state.get("_psico_afirmativo") else None; st.session_state["_psico_afirmativo"] = False
            else:
                st.session_state["_psico_preguntar"], st.session_state["_psico_dni"], st.session_state["_psico_timestamp"] = True, dni, time.time()
                return False, "PREGUNTA_PSICO", "", {"alumno": al, "alerta_toe": alertas_toe}
        else:
            estado_forzado = None; _clr_psico()
        est = PUNTUAL if (estado_forzado == "Puntual" or ha <= v["hora_limite_efectiva"]) else TARDANZA
        just_final = 1 if permiso else 0
        try: cur.execute("INSERT INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,origen,periodo_id,dia_especial_id) VALUES(?,?,?,?,?,?,?,?,?,?)", (al["id"], fecha_d, v["id"], tipo_real, ha, est, just_final, origen, pid, dia_id))
        except Exception as e:
            if "unique" in str(e).lower() or "duplicate" in str(e).lower(): return False, "ERROR", _nombre_completo(al) + " ya registro hoy (carrera)", {}
            raise
        n, acc = 0, None
        if est == TARDANZA:
            n = n_previas + 1; acc = ACC_PERDONADO if n < limite else ACC_DERIVADO
            try: cur.execute('INSERT INTO tardanzas(alumno_id,fecha,hora,numero,accion,justificada,origen,registrado_por,"timestamp",periodo_id) VALUES(?,?,?,?,?,?,?,?,?,?)', (al["id"], fecha_d, ha, n, acc, just_final, origen, usuario["usuario"], timestamp_str(), pid))
            except Exception as e:
                if "unique" not in str(e).lower() and "duplicate" not in str(e).lower(): log.warning("tardanza: %s", e)
    if est == TARDANZA:
        alcanzo_limite, ultima_oport = (n >= limite), ((n == limite - 1) and not (n >= limite))
        msg = _nombre_completo(al) + " | " + al["grado"] + " " + al["seccion"] + f" | Tardanza {n}a ({acc}){' [JUSTIFICADA]' if just_final else ''} {ha}"
        if alcanzo_limite: msg += " MAÑANA NO PODRA ESCANEAR"
        elif ultima_oport: msg += " Ultima oportunidad"
        return True, "TARDANZA", msg, {"alumno": al, "numero": n, "accion": acc, "evento_nombre": ev_nombre, "alcanzo_limite": alcanzo_limite, "ultima_oportunidad": ultima_oport, "alerta_toe": alertas_toe}
    return True, "PUNTUAL", _nombre_completo(al) + " | " + al["grado"] + " " + al["seccion"] + " | " + tipo_real.upper() + " Puntual " + ha, {"alumno": al, "evento_nombre": ev_nombre, "alerta_toe": alertas_toe}
def procesar_faltas_parciales():
    try:
        tm = next((t for t in listar_turnos() if t["nombre"] == "Mañana"), None)
        if tm:
            vc = next((v for v in listar_ventanas(tm["id"]) if v["tipo"] == "clases"), None)
            if vc and hora_corta() > vc["hora_cierre"]: _clr_psico()
    except Exception: pass
    fecha_d, fecha_str, h, per = hoy_date(), hoy_str(), hora_corta(), obtener_periodo_activo(); pid = per["id"] if per else None
    with cursor() as (con, cur):
        if cur.execute("SELECT 1 FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='feriado' LIMIT 1", (fecha_d,)).fetchone(): return
        perm_set = {r["alumno_id"] for r in cur.execute("SELECT DISTINCT alumno_id FROM permisos WHERE activo=1 AND fecha_inicio<=? AND fecha_fin>=?", (to_date(fecha_str), to_date(fecha_str))).fetchall()}
        jp_map = {r["alumno_id"]: r["id"] for r in cur.execute("SELECT id,alumno_id FROM justificaciones_previas WHERE fecha_objetivo=? AND tipo='Falta' AND aplicada=0", (to_date(fecha_str),)).fetchall()}
        al_turno, ya_map = {}, {}
        for r in cur.execute("SELECT a.id,s.turno_id FROM alumnos a JOIN secciones s ON a.seccion_id=s.id WHERE a.activo=1").fetchall(): al_turno.setdefault(r["turno_id"], []).append(r["id"])
        for r in cur.execute("SELECT alumno_id,ventana_id FROM asistencias WHERE fecha=? AND ventana_id IS NOT NULL", (fecha_d,)).fetchall(): ya_map.setdefault(r["ventana_id"], set()).add(r["alumno_id"])
        ins_rows, jp_used = [], []
        for t in listar_turnos():
            als = al_turno.get(t["id"], [])
            if not als: continue
            for v in listar_ventanas(t["id"]):
                if h < v["hora_cierre"]: continue
                tipo, ya = ("clases" if v["tipo"] == VENT_CLASES else "reforzamiento"), ya_map.get(v["id"], set())
                est_falt = "Falta" if v["tipo"] == VENT_CLASES else "No asistio"
                for aid in als:
                    if aid in ya: continue
                    if aid in perm_set:
                        ins_rows.append((aid, fecha_d, v["id"], tipo, h, PERMISO, 1, "Permiso vigente", "auto", pid))
                    else:
                        jp_id = jp_map.get(aid) if v["tipo"] == VENT_CLASES else None
                        if jp_id: jp_used.append((jp_id,))
                        ins_rows.append((aid, fecha_d, v["id"], tipo, h, est_falt, 1 if jp_id else 0, None, "auto", pid))
        if ins_rows: cur.executemany("INSERT OR IGNORE INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,observacion,origen,periodo_id) VALUES(?,?,?,?,?,?,?,?,?,?)", ins_rows)
        if jp_used: cur.executemany("UPDATE justificaciones_previas SET aplicada=1 WHERE id=?", jp_used)
def justificar_asistencia(ida, obs, usuario):
    with cursor() as (con, cur):
        cur.execute("SELECT * FROM asistencias WHERE id=?", (ida,)); reg = cur.fetchone()
        if not reg: return False, "Registro no encontrado."
        if reg["estado"] != FALTA: return False, "Solo se pueden justificar FALTAS."
        if reg["justificada"]: return False, "Esta asistencia ya esta justificada."
        ok, msg = _puede_justificar(fmt_date(reg["fecha"]), tipo_asistencia=FALTA, ventana_id=reg["ventana_id"])
        if not ok: return False, msg
        if not obs or not obs.strip(): return False, "La observacion es obligatoria."
        cur.execute("UPDATE asistencias SET justificada=1,observacion=?,justificado_por=?,justificado_en=? WHERE id=?", (obs.strip(), usuario["usuario"], timestamp_str(), ida))
    auditar(usuario["usuario"], f"Justifico falta id={ida} motivo: {obs}", tb="asistencias", rid=ida); return True, "Falta justificada."
def quitar_justificacion(ida, usuario):
    with cursor() as (con, cur):
        cur.execute("SELECT id FROM asistencias WHERE id=?", (ida,))
        if not cur.fetchone(): return False, "Registro no encontrado."
        cur.execute("UPDATE asistencias SET justificada=0,observacion=NULL,justificado_por=NULL,justificado_en=NULL WHERE id=?", (ida,))
    auditar(usuario["usuario"], f"Quito justificacion id={ida}", tb="asistencias", rid=ida); return True, "Justificacion eliminada."
def _qr_nombre_corto(al, fallback=""):
    if not al: return fallback
    ap = (al.get("apellido_paterno") or "").strip()
    nom = (al.get("nombres") or "").strip().split(" ")[0]
    txt = f"{ap} {nom[0]}." if (ap and nom) else (ap or nom or fallback)
    return txt[:24]
def _qr_overlay_info(ok, tipo, msg, extra, fallback_dni=""):
    al = (extra or {}).get("alumno") or {}
    nom = _qr_nombre_corto(al, f"DNI {fallback_dni}" if fallback_dni else "")
    gs = f"{al.get('grado', '')} {al.get('seccion', '')}".strip() if al else ""
    nom_gs = f"{nom} ({gs})" if (nom and gs) else nom
    es_dup = (not ok and tipo == "ERROR" and ("ya registro" in msg or "ya tiene" in msg))
    if tipo == "PREGUNTA_PSICO": return "psico", "PSICOLOGÍA", f"{nom} · Confirmar abajo" if nom else "Confirmar abajo"
    if es_dup: return "duplicado", "YA REGISTRADO", nom_gs
    if tipo == "BLOQUEADO": return "bloqueado", "SUSPENDIDO" if (extra or {}).get("es_sancion_disciplinaria") else "BLOQUEADO", nom_gs
    if not ok or tipo == "ERROR":
        tit = "NO ENCONTRADO" if "no encontrado" in msg.lower() else ("FUERA HORARIO" if "fuera de horario" in msg.lower() else ("FERIADO" if "feriado" in msg.lower() else "AVISO"))
        return "error", tit, nom_gs or msg
    if tipo == "TARDANZA":
        n = (extra or {}).get("numero")
        tit = f"TARDANZA {n}ª" if n else "TARDANZA"
        sub = f"ÚLTIMA OPORT. · {nom}" if (extra or {}).get("ultima_oportunidad") else (f"MAÑANA BLOQUEO · {nom}" if (extra or {}).get("alcanzo_limite") else nom_gs)
        return "tardanza", tit, sub
    if tipo == "REFORZAMIENTO": return "reforzamiento", "REFORZAMIENTO", nom_gs
    return "puntual", "PUNTUAL", nom_gs
_QR_UI_CSS = """<style>
.qr-countdown-box{margin:6px 0 8px 0;padding:8px 12px;border-radius:10px;background:rgba(148,163,184,0.12);border:1px solid rgba(148,163,184,0.32)}
.qr-countdown-txt{font-size:0.84rem;font-weight:700;margin-bottom:5px;display:flex;justify-content:space-between;align-items:center}
.qr-countdown-track{width:100%;height:7px;border-radius:999px;background:rgba(148,163,184,0.28);overflow:hidden}
.qr-countdown-fill{height:100%;border-radius:999px;transition:width .35s linear}
</style>"""
def _auto_resolver_psico_si_expirado():
    if not st.session_state.get("_psico_preguntar"): return False
    ts_p = st.session_state.get("_psico_timestamp", 0)
    if (time.time() - ts_p) < QR_PROMPT_TIMEOUT_SEC: return False
    dni_p = st.session_state.get("_psico_dni")
    if dni_p:
        st.session_state["_ultimo_qr_scan"] = {"dni": dni_p, "ts": time.time()}
        st.session_state["_psico_afirmativo"] = False
        _procesar_escaneo(dni_p, resolviendo_psico=True)
    else:
        _clr_psico()
        st.session_state["_qr_mensajes"] = [m for m in st.session_state.get("_qr_mensajes", []) if m.get("tipo") != "PREGUNTA_PSICO"]
    return True
def _procesar_escaneo(dni, resolviendo_psico=False):
    u = st.session_state.get("user")
    if not u: return
    if st.session_state.get("_psico_preguntar") and not resolviendo_psico:
        if _auto_resolver_psico_si_expirado():
            pass
        else:
            c = st.session_state.get("_qr_sonido_contador", 0) + 1; st.session_state["_qr_sonido_contador"] = c
            hr_c = ahora().strftime("%H:%M")
            if dni == st.session_state.get("_psico_dni"):
                st.toast("Cuestionario pendiente para este alumno. Responde Sí o No.", icon=":material/psychology:")
                st.session_state["_qr_sonido_pendiente"] = {"kind": "duplicado", "nonce": c, "ts": time.time()}
                st.session_state["_qr_overlay_pendiente"] = {"kind": "psico", "title": "PSICOLOGÍA", "sub": "Responde Sí o No abajo", "hora": hr_c, "nonce": c}
            else:
                st.toast("Responde primero el cuestionario de psicología pendiente.", icon=":material/warning:")
                st.session_state["_qr_sonido_pendiente"] = {"kind": "error", "nonce": c, "ts": time.time()}
                st.session_state["_qr_overlay_pendiente"] = {"kind": "error", "title": "PENDIENTE", "sub": "Responde cuestionario abajo", "hora": hr_c, "nonce": c}
            return
    ok, tipo, msg, extra = registrar_entrada(dni, u, origen="qr")
    if resolviendo_psico: _clr_psico()
    es_dup = (not ok and tipo == "ERROR" and ("ya registro" in msg or "ya tiene" in msg))
    sonido = "error" if tipo == "PREGUNTA_PSICO" else ("duplicado" if es_dup else ("error" if (not ok and tipo == "ERROR") else ("bloqueado" if tipo == "BLOQUEADO" else ("tardanza" if (ok and tipo == "TARDANZA") else ("puntual" if ok else "error")))))
    ov_kind, ov_title, ov_sub = _qr_overlay_info(ok, tipo, msg, extra, fallback_dni=dni)
    hr_c = ahora().strftime("%H:%M")
    hist = [m for m in st.session_state.get("_qr_mensajes", []) if m.get("tipo") != "PREGUNTA_PSICO"]
    hist.insert(0, {"dni": dni, "tipo": tipo, "mensaje": msg, "extra": extra, "ts": time.time(), "hora": hr_c})
    st.session_state["_qr_mensajes"] = hist[:4]
    c = st.session_state.get("_qr_sonido_contador", 0) + 1; st.session_state["_qr_sonido_contador"] = c
    st.session_state["_qr_sonido_pendiente"] = {"kind": sonido, "nonce": c, "ts": time.time()}
    st.session_state["_qr_overlay_pendiente"] = {"kind": ov_kind, "title": ov_title, "sub": ov_sub, "hora": hr_c, "nonce": c}
def _emitir_feedback_qr(kind, title="", sub="", ov_kind=None, hora="", nonce=None, slot=None):
    ok_k = ov_kind or kind
    if kind or ok_k:
        kj, okj, tj, sj, hj, nj = json.dumps(kind or ""), json.dumps(ok_k or ""), json.dumps(title or ""), json.dumps(sub or ""), json.dumps(hora or ""), json.dumps(nonce)
        html_js = f"<script>(function(){{try{{var p=window.parent||window;if({kj}){{if(typeof p.__qrFeedback==='function')p.__qrFeedback({kj});else if(typeof window.__qrFeedback==='function')window.__qrFeedback({kj});}}if({okj}){{if(typeof p.__qrOverlay==='function')p.__qrOverlay({okj},{tj},{sj},{hj},{nj});else if(typeof window.__qrOverlay==='function')window.__qrOverlay({okj},{tj},{sj},{hj},{nj});}}}}catch(e){{}}}})();</script>"
        if slot is not None:
            with slot: st.components.v1.html(html_js, height=0)
        else:
            st.components.v1.html(html_js, height=0)
def _qr_tiene_temporizador_activo():
    ms = st.session_state.get("_qr_mensajes") or []
    return bool(ms and ms[0].get("tipo") in ("PREGUNTA_PSICO", "BLOQUEADO"))
def _render_qr_mensajes_bloque():
    mensajes = [m for m in st.session_state.get("_qr_mensajes", []) if m.get("tipo") != "PREGUNTA_PSICO" or st.session_state.get("_psico_preguntar")][:4]
    st.session_state["_qr_mensajes"] = mensajes
    if not mensajes: return
    ahora_ts = time.time()
    m0 = mensajes[0]
    if m0.get("tipo") in ("PREGUNTA_PSICO", "BLOQUEADO"):
        elapsed = ahora_ts - m0.get("ts", ahora_ts)
        restante = max(0, min(QR_PROMPT_TIMEOUT_SEC, int(QR_PROMPT_TIMEOUT_SEC - elapsed + 0.999)))
        if elapsed >= QR_PROMPT_TIMEOUT_SEC or restante <= 0:
            if m0.get("tipo") == "PREGUNTA_PSICO":
                _auto_resolver_psico_si_expirado()
            else:
                st.session_state["_qr_mensajes"] = mensajes[1:]
            st.rerun()
        st.markdown(_QR_UI_CSS, unsafe_allow_html=True)
        _render_mensaje_qr(m0, key_sfx="act", restante=restante)
    elif (ahora_ts - m0.get("ts", 0)) < 8:
        _render_alertas_toe((m0.get("extra") or {}).get("alerta_toe") or [])
@st.fragment(run_every=1)
def _frag_qr_mensajes_live():
    _render_qr_mensajes_bloque()
def escaner_qr_continuo(key="qr_scanner", scan_res=None, render_scanner=True):
    if render_scanner:
        sonido_ev = st.session_state.pop("_qr_sonido_pendiente", None)
        overlay_ev = st.session_state.pop("_qr_overlay_pendiente", None)
        result = None if st.session_state.get("_qr_desbloqueo_exitoso") else qr_scanner(key=f"qr_{key}_{st.session_state.get('_qr_mount_id', 0)}", on_scan=lambda: None, sound_event=sonido_ev, overlay_event=overlay_ev)
    else:
        result = scan_res
    s_ev, o_ev = None, None
    if result is not None and getattr(result, "qr_dni", None):
        dni, ult = str(result.qr_dni).strip(), st.session_state.get("_ultimo_qr_scan", {})
        if not (ult.get("dni") == dni and (time.time() - ult.get("ts", 0)) < 5.0):
            st.session_state["_ultimo_qr_scan"] = {"dni": dni, "ts": time.time()}; _procesar_escaneo(dni)
            s_ev = st.session_state.pop("_qr_sonido_pendiente", None) or {}
            o_ev = st.session_state.pop("_qr_overlay_pendiente", None) or {}
    desbloq = st.session_state.get("_qr_desbloqueo_exitoso")
    if desbloq:
        st.success(f"**{desbloq['nombre']}** desbloqueado con éxito. **Vuelve a escanear su QR**.")
        if st.button("OK, entendido", key="ok_desbloq_msg", type="secondary", width='stretch'):
            st.session_state.pop("_qr_desbloqueo_exitoso", None); st.session_state["_qr_mount_id"] = st.session_state.get("_qr_mount_id", 0) + 1; st.rerun()
    if _qr_tiene_temporizador_activo():
        _frag_qr_mensajes_live()
    else:
        _render_qr_mensajes_bloque()
    fb_slot = st.empty()
    if s_ev or o_ev:
        _emitir_feedback_qr(s_ev.get("kind", ""), o_ev.get("title", ""), o_ev.get("sub", ""), ov_kind=o_ev.get("kind", ""), hora=o_ev.get("hora", ""), nonce=o_ev.get("nonce"), slot=fb_slot)
    ult_scan = st.session_state.get("_ultimo_qr_scan", {})
    if ult_scan and (time.time() - ult_scan.get("ts", 0)) > 10: st.session_state.pop("_ultimo_qr_scan", None)
def _render_countdown_banner(restante, nota, color="#EAB308"):
    pct = max(0, min(100, int((restante / QR_PROMPT_TIMEOUT_SEC) * 100)))
    st.markdown(f'<div class="qr-countdown-box"><div class="qr-countdown-txt"><span>{_esc(nota)}</span><span>⏱️ {int(restante)}s</span></div><div class="qr-countdown-track"><div class="qr-countdown-fill" style="width:{pct}%;background:{color};"></div></div></div>', unsafe_allow_html=True)
def _render_mensaje_qr(msg, key_sfx="act", restante=None):
    tipo, mensaje, extra = msg["tipo"], msg["mensaje"], msg.get("extra") or {}
    alumno = extra.get("alumno") or {}; dni = alumno.get("dni")
    nom_al = _nombre_completo(alumno) if alumno else ""
    if tipo == "PREGUNTA_PSICO":
        st.warning(f"**{nom_al}** llega después de las 8:00 AM. ¿Viene de cita psicológica?", icon=":material/psychology:")
        if restante is not None and key_sfx == "act":
            _render_countdown_banner(restante, "Se marcará tardanza y se cerrará solo en", color="#F59E0B")
        if key_sfx == "act":
            c1, c2 = st.columns(2)
            for col, lbl, val, kf, kw in [(c1, "Sí, es de psicología", True, f"psico_si_{dni}_{key_sfx}", {"type": "primary"}), (c2, "No, marcar tardanza", False, f"psico_no_{dni}_{key_sfx}", {})]:
                if col.button(lbl, width='stretch', key=kf, **kw):
                    st.session_state["_ultimo_qr_scan"] = {"dni": dni, "ts": time.time()}
                    st.session_state["_psico_preguntar"], st.session_state["_psico_dni"], st.session_state["_psico_afirmativo"] = True, dni, val
                    _procesar_escaneo(dni, resolviendo_psico=True); st.rerun()
        return
    if key_sfx == "act": _render_alertas_toe(extra.get("alerta_toe") or [])
    if key_sfx == "act" and tipo == "BLOQUEADO" and alumno and alumno.get("id"):
        aid = alumno["id"]
        if extra.get("es_sancion_disciplinaria"):
            sanc = extra.get("sancion") or {}
            st.error(f"**{nom_al}** — {sanc.get('tipo', 'Sanción')}: {sanc.get('motivo', '')}. Retener y derivar a Dirección.", icon=":material/block:")
            if restante is not None:
                _render_countdown_banner(restante, "Este aviso desaparecerá automáticamente en", color="#EF4444")
            if st.session_state["user"]["rol"] in ("Admin", "Direccion") and sanc.get("id"):
                if st.button("Levantar sancion desde Direccion", key=f"desbloq_sanc_{aid}_{key_sfx}", type="primary", width='stretch'):
                    levantar_suspension(sanc["id"], st.session_state["user"], "Levantamiento desde control de puerta por Direccion")
                    st.session_state["_qr_desbloqueo_exitoso"] = {"dni": dni, "nombre": nom_al}; st.session_state.pop("_qr_mensajes", None); st.rerun()
        else:
            st.error(f"**{nom_al}** — BLOQUEADO. ¿Deseas desbloquear a este estudiante ahora?", icon=":material/block:")
            if restante is not None:
                _render_countdown_banner(restante, "Si no respondes, quedará bloqueado y desaparecerá en", color="#EF4444")
            c1, c2 = st.columns(2)
            if c1.button("Si, desbloquear", key=f"desbloq_si_{aid}_{key_sfx}", type="primary", width='stretch'):
                liberar_bloqueo(aid, st.session_state["user"], "Desbloqueo inmediato desde escaneo QR")
                st.session_state["_qr_desbloqueo_exitoso"] = {"dni": dni, "nombre": nom_al}; st.session_state.pop("_qr_mensajes", None); st.rerun()
            if c2.button("No, dejarlo bloqueado", key=f"desbloq_no_{aid}_{key_sfx}", width='stretch'):
                if st.session_state.get("_qr_mensajes"): st.session_state["_qr_mensajes"] = st.session_state["_qr_mensajes"][1:]
                st.rerun()
def perfil_alumno_datos(idal):
    try:
        rows = _sql_al_full("a.id=?", (idal,))
        if not rows: return {}
        a = rows[0]; a["retirado_en"] = fmt_ts(a.get("retirado_en"))
    except Exception: log.exception("perfil_alumno_datos: alumno_id=%s", idal); return {}
    da = _safe_df(lambda: leer_df("SELECT a.id,a.fecha,a.hora,a.tipo,a.estado,COALESCE(a.justificada,0) AS justificada,COALESCE(a.observacion,'') AS observacion,COALESCE(a.origen,'qr') AS origen,COALESCE(a.justificado_por,'') AS justificado_por,COALESCE(a.justificado_en,'') AS justificado_en,COALESCE(d.descripcion,'') AS evento_nombre,a.ventana_id FROM asistencias a LEFT JOIN dias_especiales d ON a.dia_especial_id=d.id WHERE a.alumno_id=? ORDER BY a.fecha DESC,a.hora DESC", (idal,)), ["id", "fecha", "hora", "tipo", "estado", "justificada", "observacion", "origen", "justificado_por", "justificado_en", "evento_nombre", "ventana_id"])
    dt = _safe_df(lambda: leer_df('SELECT fecha,hora,numero AS "N",accion,COALESCE(justificada,0) AS justificada,COALESCE(origen,\'qr\') AS origen FROM tardanzas WHERE alumno_id=? ORDER BY fecha DESC,hora DESC', (idal,)), ["fecha", "hora", "N", "accion", "justificada", "origen"])
    db = _safe_df(lambda: leer_df("SELECT fecha_inicio,COALESCE(fecha_fin,'-') AS fecha_fin,COALESCE(motivo,'') AS motivo,COALESCE(activo,0) AS activo FROM bloqueos WHERE alumno_id=? ORDER BY fecha_inicio DESC", (idal,)), ["fecha_inicio", "fecha_fin", "motivo", "activo"])
    dp = _safe_df(lambda: leer_df("SELECT id,fecha_inicio,fecha_fin,COALESCE(motivo,'') AS motivo,COALESCE(activo,0) AS activo,COALESCE(creado_por,'') AS creado_por FROM permisos WHERE alumno_id=? ORDER BY fecha_inicio DESC", (idal,)), ["id", "fecha_inicio", "fecha_fin", "motivo", "activo", "creado_por"])
    dj = _safe_df(lambda: leer_df("SELECT id,fecha_objetivo,tipo,COALESCE(motivo,'') AS motivo,COALESCE(aplicada,0) AS aplicada,COALESCE(creado_por,'') AS creado_por FROM justificaciones_previas WHERE alumno_id=? ORDER BY fecha_objetivo DESC", (idal,)), ["id", "fecha_objetivo", "tipo", "motivo", "aplicada", "creado_por"])
    he = (not da.empty and "estado" in da.columns)
    tp, tf, tt = (int((da["estado"] == PUNTUAL).sum()), int((da["estado"] == FALTA).sum()), int((da["estado"] == TARDANZA).sum())) if he else (0, 0, 0)
    tr = int(((da["tipo"] == "reforzamiento") & (da["estado"] == REF_ASISTIO)).sum()) if (he and "tipo" in da.columns) else 0
    reinc = _es_reincidente(idal)
    return {"alumno": a, "asistencias": da, "tardanzas": dt, "bloqueos": db, "permisos": dp, "justificaciones_previas": dj, "total_puntuales": tp, "total_faltas": tf, "total_tardanzas": tt, "total_ref_asistio": tr, "tard_injust": contar_tardanzas_injustificadas(idal), "n_ciclo": contar_tardanzas_desde_ultimo_desbloqueo(idal), "reincidente": reinc, "limite": calcular_limite(reinc), "bloqueado": alumno_bloqueado(idal) is not None}
def _do_rerun(scope="app"):
    if scope == "fragment": st.rerun(scope="fragment")
    else: st.rerun()
def _render_form_incidencia(al, usuario, kp="inc_form", r_toe=None, rerun_scope=None):
    st.subheader(f"Registro TOE — {_nombre_completo(al)}", icon=":material/post_add:")
    r_toe = r_toe if r_toe is not None else _resumen_toe_alumno(al["id"])
    _kpis([("Leves (ciclo)", r_toe["leves_pend"]), ("Graves (ciclo)", r_toe["graves_pend"]), ("Muy Graves", r_toe["total_muy_graves"]), ("Suspensiones", r_toe["total_suspensiones"])])
    if r_toe["leves_pend"] == 2: st.warning("Atención: con 1 falta leve más escalará a Falta Grave (7.3.1.b) y Suspensión de 3 días hábiles.", icon=":material/warning:")
    if r_toe["graves_pend"] == 2: st.warning("Atención: con 1 falta grave más escalará automáticamente a Falta Muy Grave.", icon=":material/warning:")
    gravedad = st.radio("Clasificación de la falta (Num. 7.1)", ["Leve", "Grave", "Muy Grave"], horizontal=True, key=f"{kp}_grav_{al['id']}")
    ops_cat = {f"[{cod}] {txt}": (cod, txt) for cod, txt in FALTAS_DS_021[gravedad]}
    cod_ds, tip_ds = ops_cat[st.selectbox("Tipificación oficial D.S. 021-2026-MINEDU", list(ops_cat.keys()), key=f"{kp}_cat_{al['id']}_{gravedad}")]
    with st.form(f"{kp}_frm_{al['id']}", border=True):
        c1, c2 = st.columns(2)
        lugar, testigos = c1.text_input("Lugar de los hechos", value="Patio / Aula", key=f"{kp}_lug_{al['id']}"), c2.text_input("Testigos (opcional)", placeholder="Nombres de testigos si hubo", key=f"{kp}_tes_{al['id']}")
        desc = st.text_area("Descripción objetiva, clara y cronológica (Num. 8.2 — sin calificativos subjetivos)", placeholder="Describa exactamente lo ocurrido...", key=f"{kp}_desc_{al['id']}")
        accion_inm = st.text_input("Intervención inmediata / contención (Num. 8.1)", value="Se detuvo la conducta y se orientó al estudiante.", key=f"{kp}_acc_{al['id']}")
        if gravedad == "Leve":
            m_sel, m_ext = st.selectbox("Medida correctiva formativa (Num. 8.3.1)", MEDIDAS_CORRECTIVAS_DS, key=f"{kp}_med_{al['id']}"), st.text_input("Detalle de la medida correctiva", key=f"{kp}_medd_{al['id']}")
            medida_final = m_sel + (f": {m_ext.strip()}" if m_ext.strip() else "")
        else:
            st.info("Falta Grave/Muy Grave: alerta de 24h a Dirección y Suspensión temporal automática de 3 días hábiles (salvo derivación al Comité).", icon=":material/gavel:")
            medida_final = st.text_input("Medida o disposición adicional", value="Suspensión temporal (3 días hábiles) y citación formal a apoderado (Num. 8.3.2.a / 9.1.b)", key=f"{kp}_medg_{al['id']}")
        c_chk1, c_chk2 = st.columns(2)
        duda_com = c_chk1.checkbox("Duda de gravedad: derivar al Comité de Bienestar (3 días hábiles, sin suspensión previa - Num. 7.2)", key=f"{kp}_duda_{al['id']}")
        der_psi = c_chk1.checkbox("Requiere acompañamiento / derivación psicológica (Num. 8.3.1)", key=f"{kp}_psi_{al['id']}")
        proc_viol = c_chk2.checkbox("Activar protocolo de violencia escolar / SíseVe (Num. 8.2)", key=f"{kp}_viol_{al['id']}")
        inf_penal = c_chk2.checkbox("Presunta infracción penal — comunicar a Comisaría/Fiscalía (Num. 7.5)", key=f"{kp}_pen_{al['id']}")
        with st.expander("Versión / Descargo inicial (opcional — puedes completarlo después)", expanded=False, icon=":material/record_voice_over:"):
            v_est, v_apo = st.text_area("Versión del estudiante", key=f"{kp}_vest_{al['id']}"), st.text_area("Versión del padre/apoderado", key=f"{kp}_vapo_{al['id']}")
        st.caption("Numeral X (10.1-10.4): Prohibido castigo físico/humillante o impedir ingreso físico por tardanza/presentación.")
        if st.form_submit_button("Registrar Incidencia TOE", type="primary", icon=":material/save:", use_container_width=True):
            ok, msg, inc_id, avisos = registrar_incidencia(al["id"], gravedad, cod_ds, tip_ds, desc, lugar, testigos, accion_inm, medida_final, usuario, duda_comite=duda_com, proc_violencia=proc_viol, inf_penal=inf_penal, der_psico=der_psi, version_est=v_est, version_apo=v_apo)
            if ok:
                st.session_state[f"_{kp}_ultimo_res"] = {"inc_id": inc_id, "msg": msg, "avisos": avisos, "al_id": al["id"]}
                st.toast(msg, icon=":material/check_circle:")
                if rerun_scope: _do_rerun(rerun_scope)
            else: st.error(msg, icon=":material/error:")
    ult_res = st.session_state.get(f"_{kp}_ultimo_res")
    if ult_res and ult_res.get("al_id") == al["id"]:
        st.success(ult_res["msg"], icon=":material/check_circle:")
        for av in ult_res.get("avisos", []): st.warning(av, icon=":material/gavel:")
        inc_row = _cur_one("SELECT * FROM incidencias WHERE id=?", (ult_res["inc_id"],))
        if inc_row:
            inc_d = dict(inc_row); cb1, cb2 = st.columns(2)
            if (pdf_acta := generar_acta_incidencia_pdf(inc_d["id"])):
                cb1.download_button("Descargar Acta PDF (Num. 8.2)", pdf_acta, f"acta_incidencia_{inc_d['id']}_{al['dni']}.pdf", "application/pdf", key=f"{kp}_dl_pdf_{inc_d['id']}", icon=":material/picture_as_pdf:", use_container_width=True)
            if (wa_url := _url_whatsapp_toe(al, inc_d)):
                cb2.link_button("Notificar por WhatsApp al apoderado", wa_url, icon=":material/chat:", use_container_width=True)
@st.fragment
def _frag_perfil_incidencias(al, usuario, kp="pinc"):
    av_k = f"_aviso_{kp}_{al['id']}"
    _render_flash(av_k, banner=True)
    r_toe = _resumen_toe_alumno(al["id"]); _render_alertas_toe(_alertas_disciplinarias_qr(al["id"], r_toe=r_toe))
    _kpis([("Estado TOE", _est_toe_lbl(r_toe)), ("Leves (ciclo)", r_toe["leves_pend"]), ("Graves (ciclo)", r_toe["graves_pend"]), ("Muy Graves", r_toe["total_muy_graves"]), ("Suspensiones", r_toe["total_suspensiones"])])
    with st.expander("Registrar nueva incidencia para este alumno", expanded=False, icon=":material/add_alert:"):
        _render_form_incidencia(al, usuario, kp=f"{kp}_new", r_toe=r_toe, rerun_scope="fragment")
    df_s = _safe_df(lambda: leer_df("SELECT * FROM suspensiones WHERE alumno_id=? ORDER BY id DESC", (al["id"],)))
    if not df_s.empty:
        with st.container(border=True):
            st.subheader("Medidas Sancionadoras", icon=":material/gavel:")
            for _, sr in df_s.iterrows():
                estado_s = "VIGENTE" if sr["activo"] == 1 else "Cumplida / Levantada"
                st.write(f"**#{sr['id']} — {sr['tipo']}** ({estado_s}) | Inicio: {sr['fecha_inicio']} | Fin: {sr['fecha_fin'] or '-'} | {sr['motivo']}")
                if sr["activo"] == 1 and usuario["rol"] in ("Admin", "Direccion"):
                    with st.expander(f"Gestionar medida #{sr['id']}", icon=":material/tune:"):
                        mot_lev = st.text_input("Motivo para levantar / cerrar medida", key=f"{kp}_lev_m_{sr['id']}")
                        if st.button("Levantar medida", key=f"{kp}_lev_b_{sr['id']}", icon=":material/lock_open:"): _frag_ok_rerun(*levantar_suspension(int(sr["id"]), usuario, mot_lev), key=av_k)
                if sr["tipo"] == "Separacion Definitiva":
                    recs = leer_df("SELECT * FROM reconsideraciones WHERE suspension_id=? ORDER BY id DESC", (int(sr["id"]),))
                    if recs.empty and sr["activo"] == 1:
                        with st.expander("Registrar Reconsideración (Num. 9.2 — plazo 3 días hábiles)", icon=":material/balance:"):
                            sol_r, fund_r = st.text_input("Solicitante (Padre/Madre/Tutor)", key=f"{kp}_rsol_{sr['id']}"), st.text_area("Fundamento de la reconsideración", key=f"{kp}_rfun_{sr['id']}")
                            if st.button("Registrar Reconsideración", key=f"{kp}_rbtn_{sr['id']}", type="primary", icon=":material/save:"): _frag_ok_rerun(*registrar_reconsideracion(int(sr["id"]), al["id"], sol_r, fund_r, usuario), key=av_k)
                    elif not recs.empty:
                        for _, rr in recs.iterrows():
                            st.info(f"Reconsideración #{rr['id']} ({rr['estado']}) | Solicitud: {rr['fecha_solicitud']} | Límite (5 días hábiles): {rr['fecha_limite_resolucion']}", icon=":material/balance:")
                            if rr["estado"] == "Pendiente" and usuario["rol"] in ("Admin", "Direccion"):
                                det_r = st.text_input("Resolución (Director + Comité de Bienestar)", key=f"{kp}_rdet_{rr['id']}")
                                rc1, rc2 = st.columns(2)
                                if rc1.button("Declarar Fundada (Revocar)", key=f"{kp}_rf1_{rr['id']}", type="primary", icon=":material/check:", use_container_width=True): _frag_ok_rerun(*resolver_reconsideracion(int(rr["id"]), True, det_r, usuario), key=av_k)
                                if rc2.button("Declarar Infundada (Confirmar)", key=f"{kp}_rf2_{rr['id']}", icon=":material/close:", use_container_width=True): _frag_ok_rerun(*resolver_reconsideracion(int(rr["id"]), False, det_r, usuario), key=av_k)
    if usuario["rol"] in ("Admin", "Direccion") and not r_toe["separacion_definitiva"]:
        with st.expander("Acción Directoral: Matrícula Condicional / Separación Definitiva (Num. 8.3.2.b-c)", icon=":material/admin_panel_settings:"):
            c_d1, c_d2 = st.columns(2)
            with c_d1:
                mot_mc = st.text_input("Sustento Matrícula Condicional (Num. 8.3.2.b)", key=f"{kp}_mc_m_{al['id']}")
                if st.button("Activar Matrícula Condicional", key=f"{kp}_mc_b_{al['id']}", use_container_width=True, icon=":material/warning:"):
                    if not mot_mc.strip(): st.error("Ingresa el sustento.", icon=":material/error:")
                    else:
                        p = obtener_periodo_activo(); pid = p["id"] if p else None
                        escribir("INSERT INTO suspensiones(alumno_id,periodo_id,tipo,dias_habiles,fecha_inicio,motivo,activo,creado_por,created_at) VALUES(?,?,'Matricula Condicional',0,?,?,1,?,?)", (al["id"], pid, hoy_str(), mot_mc.strip(), usuario["usuario"], timestamp_str()))
                        _clr_susp(); auditar(usuario["usuario"], f"Activo Matricula Condicional alumno_id={al['id']}", tb="suspensiones", rid=al["id"])
                        _frag_ok_rerun(True, "Matrícula condicional activada.", key=av_k)
            with c_d2:
                mot_sd, notif_ug = st.text_input("Sustento Separación Definitiva (Num. 8.3.2.c)", key=f"{kp}_sd_m_{al['id']}"), st.checkbox("Comunicado a UGEL (continuidad educativa)", key=f"{kp}_sd_ug_{al['id']}")
                if confirmar_accion(f"{kp}_sd_{al['id']}", "Emitir Separación Definitiva", "Confirmar separación definitiva (Num. 8.3.2.c)", icon=":material/gavel:"):
                    _frag_ok_rerun(*emitir_separacion_definitiva(al["id"], None, mot_sd, usuario, notif_ugel=notif_ug), key=av_k)
    df_inc = _safe_df(lambda: leer_df("SELECT * FROM incidencias WHERE alumno_id=? ORDER BY id DESC", (al["id"],)))
    st.subheader("Historial de Incidencias (TOE)", icon=":material/history:")
    if df_inc.empty: st.info("Sin incidencias disciplinarias registradas para este alumno.", icon=":material/check_circle:"); return
    for _, inc in df_inc.iterrows():
        inc_d = dict(inc)
        with st.expander(f"#{inc_d['id']} | {inc_d['fecha']} {inc_d['hora']} | {inc_d['gravedad'].upper()} [{inc_d['codigo_ds']}] — {inc_d['estado']}", icon=":material/description:"):
            st.write(f"**Tipificación:** {inc_d['tipificacion']}  \n**Lugar:** {inc_d.get('lugar') or '-'} | **Registrado por:** {inc_d.get('registrado_por') or '-'}")
            st.write(f"**Hechos (Num. 8.2):** {inc_d['descripcion_objetiva']}")
            if inc_d.get("testigos"): st.write(f"**Testigos:** {inc_d['testigos']}")
            st.write(f"**Medida ({inc_d.get('medida_tipo') or '-'}):** {inc_d.get('medida_detalle') or '-'}")
            if inc_d.get("presunta_infraccion_penal"): st.error("Presunta infracción penal (Num. 7.5): Comunicar de inmediato a Comisaría / Fiscalía.", icon=":material/local_police:")
            if inc_d.get("protocolo_violencia"): st.warning("Protocolo de violencia escolar / SíseVe activado (Num. 8.2).", icon=":material/shield:")
            if inc_d.get("duda_comite") and not inc_d.get("comite_resuelto"):
                st.warning(f"En evaluación por Comité de Bienestar (Límite: {inc_d.get('fecha_limite_comite')}).", icon=":material/groups:")
                if usuario["rol"] in ("Admin", "Direccion"):
                    gf, m_com = st.selectbox("Resolución Comité", ["Leve", "Grave", "Muy Grave"], key=f"{kp}_com_g_{inc_d['id']}"), st.text_input("Medida determinada", key=f"{kp}_com_m_{inc_d['id']}")
                    if st.button("Dirimir caso (Comité)", key=f"{kp}_com_b_{inc_d['id']}", type="primary", icon=":material/gavel:"):
                        ok, msg, _ = resolver_duda_comite(int(inc_d["id"]), gf, inc_d["codigo_ds"], inc_d["tipificacion"], m_com, usuario)
                        _frag_ok_rerun(ok, msg, key=av_k)
            if inc_d["gravedad"] in ("Grave", "Muy Grave") and not inc_d.get("notificado_direccion") and usuario["rol"] in ("Admin", "Direccion"):
                if st.button("Marcar atendido/notificado por Dirección (24h)", key=f"{kp}_dir_{inc_d['id']}", icon=":material/verified:"):
                    escribir("UPDATE incidencias SET notificado_direccion=1,notificado_direccion_en=?,estado='Con Medida' WHERE id=?", (timestamp_str(), int(inc_d["id"])))
                    _frag_ok_rerun(True, "Marcado como atendido por Dirección.", key=av_k)
            with st.form(f"{kp}_desc_frm_{inc_d['id']}", border=False):
                c_v1, c_v2 = st.columns(2)
                ve = c_v1.text_input("Versión del estudiante (Num. 8.2)", value=inc_d.get("version_estudiante") or "", key=f"{kp}_ve_{inc_d['id']}")
                va = c_v2.text_input("Versión del padre/apoderado (Num. 8.2)", value=inc_d.get("version_apoderado") or "", key=f"{kp}_va_{inc_d['id']}")
                if st.form_submit_button("Guardar versiones / descargo", icon=":material/edit_note:"): _frag_ok_rerun(*guardar_descargo_incidencia(int(inc_d["id"]), ve, va, usuario), key=av_k)
            b1, b2 = st.columns(2)
            if (pdf_acta := generar_acta_incidencia_pdf(int(inc_d["id"]))):
                b1.download_button("Acta Formal PDF", pdf_acta, f"acta_{inc_d['id']}_{al['dni']}.pdf", "application/pdf", key=f"{kp}_pdf_{inc_d['id']}", icon=":material/picture_as_pdf:", use_container_width=True)
            if (wa_u := _url_whatsapp_toe(al, inc_d)):
                b2.link_button("WhatsApp Apoderado", wa_u, icon=":material/chat:", use_container_width=True)
@st.cache_data(ttl=120, max_entries=128)
def _df_a_xlsx_cached(df, hoja="Datos"):
    return df_a_xlsx(df, hoja)
@st.cache_data(ttl=120, max_entries=128)
def _pdf_resumen_alumno_cached(idal, tp, tt, tf, tr, tard_injust, len_ast, just_sum, n_aux):
    return pdf_resumen_alumno(idal)
@st.fragment
def _frag_perfil_asistencia(al_id, kp_base, usuario):
    av_k = f"_aviso_asist_{al_id}"
    _render_flash(av_k, banner=True)
    d = perfil_alumno_datos(al_id)
    if not d: st.warning("Alumno no encontrado.", icon=":material/person_off:"); return
    al = d["alumno"]
    _kpis([("Puntuales", d['total_puntuales']), ("Tardanzas", d['total_tardanzas']), ("Faltas", d['total_faltas']), ("Reforzamiento", d['total_ref_asistio']), ("Tard. Injust.", d['tard_injust'])])
    _kpis([("Tard. ciclo", d['n_ciclo']), ("Límite permitido", d['limite']), ("Reincidente", "SI" if d['reincidente'] else "NO"), ("Bloqueado", "SI" if d['bloqueado'] else "NO")])
    c_izq, c_der = st.columns(2)
    with c_izq:
        with st.container(border=True):
            st.subheader("Bloqueo Manual (Asistencia)", icon=":material/lock:")
            if d["bloqueado"]:
                st.error("Este alumno está BLOQUEADO actualmente.", icon=":material/block:")
                if st.button("Desbloquear Alumno Ahora", type="primary", use_container_width=True, key=f"{kp_base}_btn_desbloq_manual", icon=":material/lock_open:"):
                    liberar_bloqueo(al["id"], usuario, "Desbloqueado manualmente desde perfil")
                    _frag_ok_rerun(True, "Alumno desbloqueado.", key=av_k)
            else:
                st.info("El alumno no está bloqueado.", icon=":material/verified_user:")
                motivo_m = st.text_input("Motivo del bloqueo manual (obligatorio)", key=f"{kp_base}_motivo_bloq_manual", placeholder="Ej: Tardanzas reiteradas...")
                if st.button("Bloquear Alumno Ahora", type="primary", use_container_width=True, key=f"{kp_base}_btn_bloq_manual", icon=":material/block:"):
                    if not motivo_m.strip(): st.error("El motivo es obligatorio.", icon=":material/error:")
                    else:
                        crear_bloqueo(al["id"], f"BLOQUEO MANUAL: {motivo_m.strip()}", usuario, origen="manual")
                        st.session_state[av_k] = {"msg": f"Alumno {al['nombres']} bloqueado.", "tipo": "warning", "icon": ":material/block:"}; st.rerun(scope="fragment")
    with c_der:
        with st.container(border=True):
            st.subheader("Documentos y Acciones", icon=":material/folder_open:")
            if (pdf := pdf_carnet_alumno(al["dni"])): st.download_button("Carnet QR", pdf, f"carnet_{al['dni']}.pdf", "application/pdf", use_container_width=True, key=f"{kp_base}_acc_carnet", icon=":material/badge:")
            da_df = d["asistencias"]
            st.download_button("Historial (Excel)", _df_a_xlsx_cached(da_df, "Historial"), f"historial_{al['dni']}.xlsx", use_container_width=True, key=f"{kp_base}_acc_hist", icon=":material/table_view:")
            just_sum = int(da_df["justificada"].sum()) if (not da_df.empty and "justificada" in da_df.columns) else 0
            if (pdf_res := _pdf_resumen_alumno_cached(al["id"], d["total_puntuales"], d["total_tardanzas"], d["total_faltas"], d["total_ref_asistio"], d["tard_injust"], len(da_df), just_sum, usuario.get("nombres", "Sistema"))):
                st.download_button("Resumen (PDF)", pdf_res, f"resumen_{al['dni']}.pdf", "application/pdf", use_container_width=True, key=f"{kp_base}_acc_res", icon=":material/picture_as_pdf:")
            if usuario["rol"] == "Admin":
                if al.get("activo", 1) == 1:
                    if st.button("Desactivar Alumno", use_container_width=True, key=f"{kp_base}_acc_desac", icon=":material/person_off:"): st.session_state["_desac_al"] = True
                elif st.button("Reactivar Alumno", use_container_width=True, key=f"{kp_base}_acc_reac", icon=":material/person_add:"): st.session_state["_reac_al"] = True
    for sk, tit, chk, fn in [("_desac_al", "Confirmar desactivación", "¿Estás seguro de desactivar a este alumno?", retirar_alumno), ("_reac_al", "Confirmar reactivación", "¿Estás seguro de reactivar a este alumno?", reactivar_alumno)]:
        if st.session_state.get(sk):
            with st.expander(tit, expanded=True, icon=":material/warning:"):
                if confirmar_accion(f"{kp_base}_{sk[1:]}", "Confirmar", chk):
                    ok, msg = fn(al["id"], al["dni"], usuario); st.session_state.pop(sk, None); _ok_rerun(ok, msg)
    with st.expander("Código QR del Alumno", icon=":material/qr_code_2:"): st.columns([1, 1, 1])[1].image(generar_qr_bytes(al["dni"]), width=220)
    tabs = st.tabs([":material/event_available: Asistencias", ":material/schedule: Tardanzas", ":material/block: Bloqueos", ":material/event_busy: Permisos", ":material/assignment_turned_in: Justificaciones"])
    with tabs[0]:
        if d["asistencias"].empty: st.info("Sin asistencias.", icon=":material/info:")
        else:
            for _, ast in d["asistencias"].head(50).iterrows():
                c1, c2, c3, c4 = st.columns([2, 3, 2, 1]); c1.write(f"**{ast['fecha']}**"); c2.write(str(ast['tipo']) + " - " + str(ast['estado']) + (" - " + str(ast['evento_nombre']) if ast['tipo'] == "evento" and ast.get("evento_nombre") else ""))
                if ast["estado"] == "Falta":
                    jf, jp = bool(ast["justificada"]) if not pd.isna(ast["justificada"]) else False, ast.get("justificado_por") or ""
                    c3.write(("Justificada" + (" por " + str(jp) if jp else "")) if jf else "Sin justificar")
                    if jf:
                        if c4.button("Quitar", key=f"{kp_base}_quitar_{ast['id']}", icon=":material/undo:"): _frag_ok_rerun(*quitar_justificacion(ast["id"], usuario), key=av_k)
                    else:
                        puede, _ = _puede_justificar(fmt_date(ast["fecha"]), tipo_asistencia=FALTA, ventana_id=ast.get("ventana_id"))
                        if puede:
                            if c4.button("Justificar", key=f"{kp_base}_just_{ast['id']}", icon=":material/edit_note:"): st.session_state["justif_id"] = ast["id"]; st.rerun(scope="fragment")
                        else: c4.caption("Cerrada")
                else: c3.write("-")
            if st.session_state.get("justif_id"):
                jid = st.session_state["justif_id"]; st.divider(); obs = st.text_input("Observación (obligatoria)", key=f"{kp_base}_justif_obs"); cc1, cc2 = st.columns(2)
                if cc1.button("Confirmar", type="primary", key=f"{kp_base}_justif_ok", icon=":material/check:", use_container_width=True):
                    if not obs.strip(): st.error("La observación es obligatoria.", icon=":material/error:")
                    else:
                        ok, msg = justificar_asistencia(jid, obs, usuario)
                        if ok: st.session_state.pop("justif_id", None)
                        _frag_ok_rerun(ok, msg, key=av_k)
                if cc2.button("Cancelar", key=f"{kp_base}_justif_can", icon=":material/close:", use_container_width=True): st.session_state.pop("justif_id", None); st.rerun(scope="fragment")
    with tabs[1]:
        if d["tardanzas"].empty: st.info("Sin tardanzas.", icon=":material/info:")
        else: st.dataframe(d["tardanzas"], use_container_width=True, hide_index=True)
    with tabs[2]:
        if d["bloqueos"].empty: st.info("Sin bloqueos.", icon=":material/info:")
        else: st.dataframe(d["bloqueos"], use_container_width=True, hide_index=True)
    with tabs[3]:
        if d["permisos"].empty: st.info("Sin permisos registrados.", icon=":material/info:")
        else:
            perm_fechas = [fmt_date(r["fecha"]) for r in _cur_all("SELECT fecha FROM asistencias WHERE alumno_id=? AND estado='Permiso'", (al["id"],))]
            st.caption(f"{len(d['permisos'])} permiso(s). Solo se anulan PENDIENTES (futuros).")
            for _, perm in d["permisos"].iterrows():
                c1, c2, c3 = st.columns([4, 2, 1]); activo = bool(perm["activo"]) if not pd.isna(perm["activo"]) else False
                fi_p, ff_p = to_date(perm['fecha_inicio']), to_date(perm['fecha_fin'])
                aplicado = any(fi_p <= f <= ff_p for f in perm_fechas)
                c1.write(f"**{perm['fecha_inicio']} → {perm['fecha_fin']}** — {perm['motivo']}"); c2.write("Anulado" if not activo else ("Aplicado" if aplicado else "Pendiente"))
                if activo and not aplicado and c3.button("Anular", key=f"{kp_base}_anul_perm_{perm['id']}", icon=":material/cancel:"): st.session_state["_anular_perm_id"] = int(perm["id"]); st.rerun(scope="fragment")
            if st.session_state.get("_anular_perm_id"):
                pid = st.session_state["_anular_perm_id"]; st.warning("Vas a anular este permiso (pendiente).", icon=":material/warning:")
                motivo_e = st.text_input("Motivo de anulación (opcional)", key=f"{kp_base}_anul_perm_motivo_{pid}")
                if confirmar_accion(f"{kp_base}_anul_perm_{pid}", "Confirmar anulación", "¿Seguro de anular este permiso?"):
                    ok, msg = eliminar_permiso(pid, usuario, motivo_e); st.session_state.pop("_anular_perm_id", None); _frag_ok_rerun(ok, msg, key=av_k)
                if st.button("Cancelar", key=f"{kp_base}_anul_perm_cancel_{pid}", icon=":material/close:"): st.session_state.pop("_anular_perm_id", None); st.rerun(scope="fragment")
    with tabs[4]:
        if d["justificaciones_previas"].empty: st.info("Sin justificaciones previas.", icon=":material/info:")
        else:
            dj = d["justificaciones_previas"].copy()
            dj["estado_txt"] = dj["aplicada"].apply(lambda v: "Aplicada" if str(v) == "1" else ("Anulada" if str(v) == "-1" else "Pendiente"))
            st.caption(f"{len(dj)} justificación(es) previa(s). Solo se anulan las PENDIENTES.")
            for _, jp in dj.iterrows():
                c1, c2, c3, c4 = st.columns([3, 3, 2, 1]); c1.write(f"**{jp['fecha_objetivo']}**"); c2.write(jp["motivo"]); c3.write(jp["estado_txt"])
                ap = int(jp["aplicada"]) if str(jp["aplicada"]).lstrip("-").isdigit() else 0
                if ap == 0 and c4.button("Anular", key=f"{kp_base}_anul_jp_{jp['id']}", icon=":material/cancel:"): st.session_state["_anular_jp_id"] = int(jp["id"]); st.rerun(scope="fragment")
                elif ap == -1 and c4.button("Reactivar", key=f"{kp_base}_reac_jp_{jp['id']}", icon=":material/restart_alt:"): st.session_state["_reactivar_jp_id"] = int(jp["id"]); st.rerun(scope="fragment")
            for sk, tit_box, fn_box, btn_txt, chk_txt, inp_lbl, pref, is_warn in [("_anular_jp_id", "Vas a anular esta justificación previa (pendiente).", anular_justificacion_previa, "Confirmar anulación", "¿Seguro de anular esta justificación?", "Motivo de anulación (opcional)", "anul_jp", True), ("_reactivar_jp_id", "Vas a reactivar esta justificación previa (quedará pendiente).", reactivar_justificacion_previa, "Confirmar reactivación", "¿Seguro de reactivar esta justificación?", "Motivo nuevo (opcional)", "reac_jp", False)]:
                if st.session_state.get(sk):
                    jid = st.session_state[sk]; (st.warning if is_warn else st.info)(tit_box, icon=":material/warning:"); mot = st.text_input(inp_lbl, key=f"{kp_base}_{pref}_motivo_{jid}")
                    if confirmar_accion(f"{kp_base}_{pref}_{jid}", btn_txt, chk_txt): ok, msg = fn_box(jid, usuario, mot); st.session_state.pop(sk, None); _frag_ok_rerun(ok, msg, key=av_k)
                    if st.button("Cancelar", key=f"{kp_base}_{pref}_cancel_{jid}", icon=":material/close:"): st.session_state.pop(sk, None); st.rerun(scope="fragment")
def _perfil_alumno(idal, desde_escaner=False):
    al = _get_al(idal)
    if not al: st.warning("Alumno no encontrado.", icon=":material/person_off:"); st.session_state.pop("perfil_alumno_id", None); return
    usuario, r_toe = st.session_state["user"], _resumen_toe_alumno(idal)
    if st.session_state.get("_perfil_ultimo_id") != idal:
        for k in ("_anular_perm_id", "_anular_jp_id", "_reactivar_jp_id", "justif_id"): st.session_state.pop(k, None)
    st.session_state["_perfil_ultimo_id"] = idal
    if not desde_escaner and st.button("Volver a la lista", key="volver_perfil", icon=":material/arrow_back:"):
        st.session_state.pop("perfil_alumno_id", None); st.session_state.pop("_perfil_ultimo_id", None); st.rerun()
    nombre, inicial = _nombre_completo(al), (al['apellido_paterno'] or al['nombres'] or "?")[0].upper()
    est_asist, est_toe = ("BLOQUEADO" if alumno_bloqueado(idal) is not None else "ACTIVO"), _est_toe_lbl(r_toe)
    with st.container(border=True):
        c1, c2, c3 = st.columns([1, 3, 2])
        c1.markdown(f"<div style='text-align:center;font-size:3rem;font-weight:900;line-height:1.1;border:1px solid rgba(128,128,128,0.3);border-radius:10px;padding:10px;'>{_esc(inicial)}</div>", unsafe_allow_html=True)
        c2.markdown(f"### {nombre}\n**{al['grado']} {al['seccion']}** · Turno {al['turno']} · DNI `{al['dni']}`")
        c2.caption(f"Asistencia: **{est_asist}**  |  Disciplina TOE: **{est_toe}**")
        c3.markdown(f"**Apoderado:** {al['nombre_apoderado'] or '-'}  \n**Teléfono:** {al['telefono_apoderado'] or '-'}")
    kp_base = "scan_prof" if desde_escaner else "alum_prof"
    tab_asist, tab_inc = st.tabs([":material/fact_check: Perfil de Asistencia", ":material/gavel: Perfil de Incidencias (TOE)"])
    with tab_inc: _frag_perfil_incidencias(al, usuario, kp=f"{kp_base}_toe")
    with tab_asist: _frag_perfil_asistencia(al["id"], kp_base, usuario)
def metricas_dia_turno(fecha, id_turno):
    fd = to_date(fecha)
    with cursor() as (con, cur):
        tot = cur.execute("SELECT COUNT(*) AS n FROM alumnos a JOIN secciones s ON a.seccion_id=s.id WHERE a.activo=1 AND s.turno_id=?", (id_turno,)).fetchone()["n"]
        ag = cur.execute("SELECT COALESCE(SUM(CASE WHEN ast.tipo='clases' AND ast.estado='Puntual' THEN 1 ELSE 0 END),0) AS puntuales,COALESCE(SUM(CASE WHEN ast.tipo='clases' AND ast.estado='Tardanza' THEN 1 ELSE 0 END),0) AS tardanzas,COALESCE(SUM(CASE WHEN ast.tipo='clases' AND ast.estado='Falta' THEN 1 ELSE 0 END),0) AS faltas,COALESCE(SUM(CASE WHEN ast.estado='Permiso' THEN 1 ELSE 0 END),0) AS permisos,COALESCE(SUM(CASE WHEN ast.tipo='reforzamiento' AND ast.estado='Asistio' THEN 1 ELSE 0 END),0) AS ref_asistio,COALESCE(SUM(CASE WHEN ast.justificada=1 THEN 1 ELSE 0 END),0) AS justificadas FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id WHERE ast.fecha=? AND s.turno_id=?", (fd, id_turno)).fetchone()
        blq = cur.execute("SELECT COUNT(DISTINCT b.alumno_id) AS n FROM bloqueos b JOIN alumnos a ON b.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id WHERE b.activo=1 AND s.turno_id=?", (id_turno,)).fetchone()["n"]
    return {"total": tot, "puntuales": ag["puntuales"], "tardanzas": ag["tardanzas"], "faltas": ag["faltas"], "permisos": ag["permisos"], "ref_asistio": ag["ref_asistio"], "justificadas": ag["justificadas"], "bloqueados": blq}
def ultimos_registros_turno(fecha, id_turno, limite=30): return leer_df("SELECT a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'') AS apellidos,a.nombres,g.nombre AS grado,s.nombre AS seccion,t.nombre AS turno,ast.tipo,ast.hora,ast.estado FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE ast.fecha=? AND ast.hora IS NOT NULL AND s.turno_id=? ORDER BY ast.hora DESC LIMIT ?", (to_date(fecha), id_turno, limite))
def _turnos_para_panel():
    ha, res = hora_corta(), []
    for t in sorted(listar_turnos(), key=lambda t: (0 if t["nombre"] == "Mañana" else 1, t["id"])):
        for v in listar_ventanas(t["id"]):
            if v["tipo"] == VENT_CLASES: res.append({"turno": t, "ventana": v, "estado": "activo" if v["hora_apertura"] <= ha <= v["hora_cierre"] else "cerrado"})
    return res
def reporte_cierre_anual(pid):
    return leer_df("""SELECT g.nombre AS grado,s.nombre AS seccion,t.nombre AS turno,COUNT(DISTINCT a.id) AS total_alumnos,
        (SELECT COUNT(*) FROM asistencias ast WHERE ast.periodo_id=? AND ast.alumno_id IN (SELECT id FROM alumnos WHERE seccion_id=s.id AND periodo_id=?) AND ast.estado='Puntual') AS puntuales,
        (SELECT COUNT(*) FROM asistencias ast WHERE ast.periodo_id=? AND ast.alumno_id IN (SELECT id FROM alumnos WHERE seccion_id=s.id AND periodo_id=?) AND ast.estado='Tardanza') AS tardanzas,
        (SELECT COUNT(*) FROM asistencias ast WHERE ast.periodo_id=? AND ast.alumno_id IN (SELECT id FROM alumnos WHERE seccion_id=s.id AND periodo_id=?) AND ast.estado='Falta' AND ast.justificada=0) AS faltas_injust,
        (SELECT COUNT(*) FROM asistencias ast WHERE ast.periodo_id=? AND ast.alumno_id IN (SELECT id FROM alumnos WHERE seccion_id=s.id AND periodo_id=?) AND ast.estado='Falta' AND ast.justificada=1) AS faltas_just
        FROM secciones s JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id LEFT JOIN alumnos a ON a.seccion_id=s.id AND a.periodo_id=? GROUP BY s.id,g.nombre,s.nombre,t.nombre ORDER BY t.nombre,g.nombre,s.nombre""", [pid] * 9)
def reporte_detallado_por_mes(pid):
    p = _cur_one("SELECT * FROM periodos WHERE id=?", (pid,))
    if not p: return {}
    fi = datetime.strptime(p["fecha_inicio"], "%Y-%m-%d").date() if isinstance(p["fecha_inicio"], str) else p["fecha_inicio"]
    ff = datetime.strptime(p["fecha_fin"], "%Y-%m-%d").date() if isinstance(p["fecha_fin"], str) else p["fecha_fin"]
    res, cur_d = {}, date(fi.year, fi.month, 1)
    while cur_d <= ff:
        um = monthrange(cur_d.year, cur_d.month)[1]
        res[f"{cur_d.year}-{str(cur_d.month).zfill(2)}"] = leer_df("SELECT a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'') AS apellidos,a.nombres,g.nombre AS grado,s.nombre AS seccion,t.nombre AS turno,ast.fecha,ast.hora,ast.tipo,ast.estado,ast.justificada,COALESCE(ast.observacion,'') AS observacion FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE ast.periodo_id=? AND ast.fecha BETWEEN ? AND ? ORDER BY ast.fecha,t.nombre,g.nombre,s.nombre,a.apellido_paterno", (pid, max(cur_d.replace(day=1), fi), min(cur_d.replace(day=um), ff)))
        cur_d = date(cur_d.year + 1, 1, 1) if cur_d.month == 12 else date(cur_d.year, cur_d.month + 1, 1)
    return res
def cerrar_año_escolar(usuario, pid, nuevo_nombre, fi, ff):
    if not _es_rol(usuario, "Admin"): return False, "Sin permisos."
    with cursor() as (con, cur):
        cur.execute("SELECT * FROM periodos WHERE id=?", (pid,)); p = cur.fetchone()
        if not p: return False, "Periodo no encontrado."
        if p["cerrado"]: return False, "Ese periodo ya esta cerrado."
        rep_json = None
        try: rep = reporte_cierre_anual(pid); rep_json = rep.to_json(orient="records", force_ascii=False) if not rep.empty else None
        except Exception: rep_json = None
        fs = timestamp_str()
        cur.execute("INSERT INTO cierres_anuales(periodo_id,fecha_cierre,generado_por,reporte_json) VALUES(?,?,?,?)", (pid, fs, usuario["usuario"], rep_json))
        cur.execute("UPDATE periodos SET activo=0,fecha_cierre=?,cerrado=1 WHERE id=?", (fs, pid))
        cur.execute("UPDATE alumnos SET activo=0,retirado_en=? WHERE periodo_id=?", (fs, pid))
        cur.execute("INSERT INTO periodos(nombre,fecha_inicio,fecha_fin,activo,cerrado) VALUES(?,?,?,1,0)", (nuevo_nombre, to_date(fi), to_date(ff)))
    _clear_caches(); auditar(usuario["usuario"], f"Cerro periodo {p['nombre']}", tb="periodos", rid=pid); _backup_r2("tras cerrar año", True); return True, f"Periodo '{p['nombre']}' cerrado. Nuevo: '{nuevo_nombre}'."
def listar_cierres_anuales(): return leer_df("SELECT c.id,p.nombre AS periodo,c.fecha_cierre,c.generado_por FROM cierres_anuales c JOIN periodos p ON c.periodo_id=p.id ORDER BY c.id DESC")
def _pdf_pie_cb(marca_w=None):
    from reportlab.lib import colors; from reportlab.lib.units import cm
    def _pie(canvas, doc):
        canvas.saveState(); canvas.setStrokeColor(colors.HexColor('#C4562A')); canvas.setLineWidth(1); canvas.line(2*cm, 2*cm, 19*cm, 2*cm); canvas.setFont('Helvetica', 7); canvas.setFillColor(colors.HexColor('#888888'))
        canvas.drawString(2*cm, 1.5*cm, "Documento oficial generado por el Sistema de Asistencia I.E. Yarinacocha."); canvas.drawRightString(19*cm, 1.5*cm, f"Página {doc.page}")
        if marca_w and Path("escudo.png").exists():
            try: canvas.saveState(); canvas.setFillAlpha(0.05); canvas.drawImage("escudo.png", 5.5*cm, 10*cm, width=marca_w*cm, height=10*cm, mask='auto'); canvas.restoreState()
            except Exception: pass
        canvas.restoreState()
    return _pie
def _cabecera_pdf(html_titulo, estilo_titulo, pad=8):
    from reportlab.lib import colors; from reportlab.lib.units import cm; from reportlab.platypus import Image, Paragraph, Table, TableStyle
    cab = []
    if Path("escudo.png").exists():
        try: cab = [[Paragraph(html_titulo, estilo_titulo), Image("escudo.png", width=2.5*cm, height=2.5*cm)]]
        except Exception: pass
    if not cab: cab = [[Paragraph(html_titulo, estilo_titulo), ""]]
    t = Table(cab, colWidths=[14.5*cm, 2.5*cm]); t.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE'), ('ALIGN', (1, 0), (1, 0), 'RIGHT'), ('BOTTOMPADDING', (0, 0), (-1, -1), pad), ('LINEBELOW', (0, 0), (-1, -1), 2, colors.HexColor('#C4562A'))])); return t
def generar_pdf_multilhoja(hojas, titulo_base="Reporte"):
    from reportlab.lib import colors; from reportlab.lib.pagesizes import A4; from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle; from reportlab.platypus import SimpleDocTemplate, PageBreak, Paragraph, Spacer, Table, TableStyle; from reportlab.lib.units import cm
    buf = BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=2*cm, leftMargin=2*cm, topMargin=2*cm, bottomMargin=2.5*cm); est = getSampleStyleSheet()
    e_tit, e_txt, e_blq = ParagraphStyle('TituloReporte', parent=est['Heading1'], fontSize=18, textColor=colors.HexColor('#C4562A'), spaceAfter=2, fontName='Helvetica-Bold'), ParagraphStyle('TextoReporte', parent=est['Normal'], fontSize=8, textColor=colors.HexColor('#888888'), fontName='Helvetica-Oblique'), ParagraphStyle('BloqueReporte', parent=est['Heading3'], fontSize=10, textColor=colors.HexColor('#333333'), spaceBefore=10, spaceAfter=6, fontName='Helvetica-Bold')
    el, primera, esc_ok, leyenda = [], True, Path("escudo.png").exists(), "<font color='#2E7D32'><b>P</b></font> = Puntual &nbsp;|&nbsp;<font color='#F57F17'><b>T</b></font> = Tardanza &nbsp;|&nbsp;<font color='#F9A825'><b>J</b></font> = Justificada &nbsp;|&nbsp;<font color='#C62828'><b>F</b></font> = Falta &nbsp;|&nbsp;<font color='#1565C0'><b>PERMISO</b></font> = Permiso"
    for nombre_hoja, bloques in hojas.items():
        if not primera: el.append(PageBreak())
        primera = False; sub_ts = f"<br/><font size=8 color='#888888'>Generado: {ahora().strftime('%Y-%m-%d %H:%M:%S')}</font>" if esc_ok else ""
        el += [_cabecera_pdf(f"<b>{_esc(titulo_base)}</b><br/><font size=11 color='#4A4A4A'>{_esc(nombre_hoja)}</font>{sub_ts}", e_tit, pad=10), Spacer(1, 12), Paragraph(leyenda, e_txt), Spacer(1, 10)]
        es_faltas = (nombre_hoja == "ALUMNOS QUE FALTARON")
        for titulo_bloque, df in bloques:
            el.append(Paragraph(_esc(titulo_bloque), e_blq))
            if df is None or df.empty: el += [Paragraph("Sin registros para mostrar.", e_txt), Spacer(1, 10)]; continue
            datos = [df.columns.tolist()] + df.astype(str).values.tolist()
            if es_faltas:
                t = Table(datos, colWidths=[2.0*cm, 6.5*cm, 2.0*cm, 6.5*cm], repeatRows=1)
                t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (1, 0), colors.HexColor('#43A047')), ("BACKGROUND", (2, 0), (3, 0), colors.HexColor('#E53935')), ("ALIGN", (0, 0), (0, -1), "CENTER"), ("ALIGN", (2, 0), (2, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor('#E0E0E0')), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")]), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
            else:
                cw = [(1.2 if str(c).strip().lower() == "n" else (2.0 if (str(c).strip().lower() == "estado" or "hora" in str(c).strip().lower()) else (6.0 if ("apellido" in str(c).strip().lower() or "nombre" in str(c).strip().lower()) else 2.5))) * cm for c in df.columns]
                t = Table(datos, colWidths=cw, repeatRows=1)
                estilos = [("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor('#C4562A')), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LINEBELOW", (0, 0), (-1, 0), 1.5, colors.HexColor('#C4562A')), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor('#E0E0E0')), ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F9F9F9")])]
                col_est = next((j for j, c in enumerate(df.columns) if str(c).strip().lower() == "estado"), None)
                if col_est is not None:
                    mapa = {"P": "#2E7D32", "T": "#F57F17", "J": "#F9A825", "F": "#C62828", "PERMISO": "#1565C0"}
                    for i in range(1, len(datos)):
                        v = str(datos[i][col_est]).strip().upper()
                        if v in mapa: estilos += [("TEXTCOLOR", (col_est, i), (col_est, i), colors.HexColor(mapa[v])), ("FONTNAME", (col_est, i), (col_est, i), "Helvetica-Bold")]
                t.setStyle(TableStyle(estilos))
            el += [t, Spacer(1, 15)]
    pie = _pdf_pie_cb(4); doc.build(el, onFirstPage=pie, onLaterPages=pie); buf.seek(0); return buf.getvalue()
@st.cache_resource
def _fotocheck_assets(escudo_str):
    from PIL import Image, ImageDraw, ImageFont; from pathlib import Path as _P
    BASE_DIR, W, H, FOTO_W, FOTO_H, FRANJA_W = _P(__file__).resolve().parent, 817, 550, 216, 280, 216
    NAR_O, NAR_C, NAR_F, FONDO, BLANCO, GRIS_T = (184, 92, 56), (212, 132, 96), (184, 92, 56), (255, 240, 225), (255, 255, 255), (150, 150, 150)
    fonts = {}
    def _font(size, bold=False, italic=False):
        k = (size, bold, italic)
        if k in fonts: return fonts[k]
        for n in (["arialbi.ttf"] if (bold and italic) else (["arialbd.ttf"] if bold else (["ariali.ttf"] if italic else ["arial.ttf"]))):
            try: fonts[k] = ImageFont.truetype(str(BASE_DIR / n), size); return fonts[k]
            except Exception: pass
        try: fonts[k] = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", size); return fonts[k]
        except Exception: fonts[k] = ImageFont.load_default(); return fonts[k]
    base = Image.new("RGB", (W, H), FONDO); draw = ImageDraw.Draw(base)
    for py in range(0, H, 22):
        for px in range(0, W, 22): draw.ellipse([px - 1, py - 1, px + 1, py + 1], fill=(235, 210, 180))
    if escudo_str and _P(escudo_str).exists():
        try: esc = Image.open(escudo_str).convert("RGBA").resize((280, 280), Image.LANCZOS); esc.putalpha(esc.split()[3].point(lambda p: int(p * 0.15))); base.paste(esc, ((W - 280) // 2 + 100, (H - 280) // 2), esc)
        except Exception: pass
    for y in range(H): t = y / H; draw.line([(0, y), (FRANJA_W, y)], fill=tuple(int(NAR_O[i] + (NAR_C[i] - NAR_O[i]) * t) for i in range(3)))
    esc_size = int(FRANJA_W * 0.75); esc_x, esc_y = (FRANJA_W - esc_size) // 2, max(8, (H - FOTO_H - (esc_size + 62)) // 2 + 6)
    if escudo_str and _P(escudo_str).exists():
        try: esc_f = Image.open(escudo_str).convert("RGBA").resize((esc_size, esc_size), Image.LANCZOS); base.paste(esc_f, (esc_x, esc_y), esc_f)
        except Exception: pass
    f_col, f_foto, f_tit, f_fra = _font(18, True), _font(24, True), _font(32, True), _font(32, True)
    y_txt = esc_y + esc_size + 6
    for lbl in ["INSTITUCION", "EDUCATIVA", "YARINACOCHA"]:
        tw = draw.textbbox((0, 0), lbl, font=f_col)[2] - draw.textbbox((0, 0), lbl, font=f_col)[0]
        draw.text(((FRANJA_W - tw) // 2, y_txt), lbl, fill=BLANCO, font=f_col); y_txt += 18
    foto_y = H - FOTO_H; draw.rectangle([0, foto_y, FOTO_W, H], fill=BLANCO); draw.rectangle([0, foto_y, FOTO_W - 1, H - 1], outline=NAR_F, width=1)
    bb = draw.textbbox((0, 0), "FOTO", font=f_foto); draw.text(((FOTO_W - (bb[2] - bb[0])) // 2, foto_y + (FOTO_H - (bb[3] - bb[1])) // 2), "FOTO", fill=GRIS_T, font=f_foto)
    DER_X, tit_txt = FRANJA_W + 14, "FOTOCHECK DEL ESTUDIANTE"; esp_d = W - DER_X
    tw = draw.textbbox((0, 0), tit_txt, font=f_tit)[2] - draw.textbbox((0, 0), tit_txt, font=f_tit)[0]
    draw.text((DER_X + (esp_d - tw) // 2, 10), tit_txt, fill=(17, 17, 17), font=f_tit)
    frase = 'Ser del CNY, es ser mejor'
    fw = draw.textbbox((0, 0), frase, font=f_fra)[2] - draw.textbbox((0, 0), frase, font=f_fra)[0]
    draw.text((DER_X + esp_d // 2 - fw // 2, H - 55), frase, fill=NAR_F, font=f_fra)
    return base, _font
def _generar_fotocheck_pil(alumno, escudo_path=None):
    from PIL import Image, ImageDraw; import qrcode, datetime as _dt
    base, _font = _fotocheck_assets(str(escudo_path) if escudo_path else "")
    img = base.copy(); draw = ImageDraw.Draw(img)
    W, DER_X, NEGRO, GRIS_L, f_lbl = 817, 230, (17, 17, 17), (90, 60, 30), _font(26, True)
    ap_p, ap_m, nombres, dni = (alumno.get('apellido_paterno') or "").upper(), (alumno.get('apellido_materno') or "").upper(), (alumno.get('nombres') or "").upper(), alumno["dni"]
    gval = grado_a_ui(alumno.get('grado'))
    grado, seccion, turno = (gval or "").upper(), (alumno.get('seccion') or "").upper(), (alumno.get('turno') or "").upper()
    try: per = obtener_periodo_activo(); per_txt = per["nombre"] if per else str(_dt.datetime.now().year)
    except Exception: per_txt = str(_dt.datetime.now().year)
    QR_SIZE, qr_x = 215, W - 215 - 12; ancho_info = qr_x - DER_X - 12
    def _ajustar(texto, size_ini, max_w, bold):
        for s in range(size_ini, 10, -1):
            f = _font(s, bold=bold)
            if draw.textlength(texto, font=f) <= max_w: return f
        return _font(10, bold=bold)
    INFO_Y, alto_l, ap_full = 95, 60, ap_p + " " + ap_m; y2 = INFO_Y + alto_l
    draw.text((DER_X, INFO_Y), ap_full, fill=NEGRO, font=_ajustar(ap_full, 46, ancho_info, True)); draw.text((DER_X, y2), nombres, fill=NEGRO, font=_ajustar(nombres, 46, ancho_info, True))
    for k, (lb, val) in enumerate([("DNI:", dni), ("GRADO:", f'{grado} "{seccion}"'), ("TURNO:", turno), ("PERIODO:", per_txt)], 1):
        y = y2 + k * alto_l; draw.text((DER_X, y), lb, fill=GRIS_L, font=f_lbl); an = draw.textlength(lb, font=f_lbl)
        draw.text((DER_X + int(an) + 10, y), val, fill=NEGRO, font=_ajustar(val, 42, ancho_info - int(an) - 10, True))
    qr = qrcode.QRCode(version=1, box_size=10, border=1); qr.add_data(str(dni).strip()); qr.make(fit=True)
    img.paste(qr.make_image(fill_color="black", back_color="white").convert("RGB").resize((QR_SIZE, QR_SIZE), Image.LANCZOS), (qr_x, 65))
    return img
def _render_carnets(filas, titulo=None):
    import tempfile, os, gc; from reportlab.lib.pagesizes import A4; from reportlab.lib.styles import getSampleStyleSheet; from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle, Image as RLImage
    tf = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf"); temp_path = tf.name; tf.close()
    m, MM = 5, 2.8346; ANCHO, ALTO = 85.0 * MM, 53.0 * MM; esc = Path("escudo.png")
    doc = SimpleDocTemplate(temp_path, pagesize=A4, rightMargin=m, leftMargin=m, topMargin=m, bottomMargin=m)
    def _fotocheck(al): ib = BytesIO(); _generar_fotocheck_pil(al, esc if esc.exists() else None).save(ib, format="PNG"); ib.seek(0); return RLImage(ib, width=ANCHO, height=ALTO)
    el = [Paragraph(f"<b>{_esc(titulo)}</b>", getSampleStyleSheet()["Heading2"]), Spacer(1, 6)] if titulo else []
    sep_x, sep_y, caben_x = 6, 10, 2; caben_y = max(1, int((A4[1] - 2 * m + sep_y) // (ALTO + sep_y)))
    for i in range(0, len(filas), caben_x * caben_y):
        f_lote = [_fotocheck(a) for a in filas[i:i + caben_x * caben_y]]
        t_filas = [f_lote[j:j + caben_x] + [""] * max(0, caben_x - len(f_lote[j:j + caben_x])) for j in range(0, len(f_lote), caben_x)]
        while len(t_filas) < caben_y: t_filas.append([""] * caben_x)
        t = Table(t_filas, colWidths=[ANCHO, ANCHO], rowHeights=[ALTO] * len(t_filas), hAlign="CENTER")
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("LEFTPADDING", (0, 0), (-1, -1), sep_x/2), ("RIGHTPADDING", (0, 0), (-1, -1), sep_x/2), ("TOPPADDING", (0, 0), (-1, -1), sep_y/2), ("BOTTOMPADDING", (0, 0), (-1, -1), sep_y/2)]))
        el.append(t)
        if i + caben_x * caben_y < len(filas): el.append(PageBreak())
        del f_lote; gc.collect()
    try:
        doc.build(el)
        with open(temp_path, "rb") as f: return f.read()
    finally:
        try: os.remove(temp_path)
        except Exception: pass
def _filas_alumnos_por_seccion(idsec): return _sql_al_full("a.seccion_id=? AND a.activo=1", (idsec,), "ORDER BY a.apellido_paterno,a.apellido_materno")
def pdf_carnets_por_seccion(idsec): f = _filas_alumnos_por_seccion(idsec); return _render_carnets(f) if f else None
def pdf_carnets_seleccionados(ids, titulo=None): return None if not ids else (_render_carnets(f, titulo) if (f := _sql_al_full(f"a.id IN ({','.join(['?']*len(ids))}) AND a.activo=1", tuple(ids), "ORDER BY a.apellido_paterno,a.apellido_materno")) else None)
def pdf_carnets_todos(): f = _sql_al_full("a.activo=1", (), "ORDER BY t.nombre,g.nombre,s.nombre,a.apellido_paterno,a.apellido_materno"); return _render_carnets(f, "Carnets - Todos los salones") if f else None
@st.cache_data(ttl=300, max_entries=256)
def _pdf_carnet_individual_cached(dni, nombres, ap_p, ap_m, grado, seccion, turno, per_txt):
    from reportlab.pdfgen import canvas as pdfcanvas; from reportlab.lib.pagesizes import mm; from reportlab.lib.utils import ImageReader
    al = {"dni": dni, "nombres": nombres, "apellido_paterno": ap_p, "apellido_materno": ap_m, "grado": grado, "seccion": seccion, "turno": turno}
    ib = BytesIO(); _generar_fotocheck_pil(al, Path("escudo.png") if Path("escudo.png").exists() else None).save(ib, format="PNG"); ib.seek(0)
    w, h, buf = 85 * mm, 53 * mm, BytesIO(); c = pdfcanvas.Canvas(buf, pagesize=(w, h)); c.drawImage(ImageReader(ib), 0, 0, width=w, height=h); c.save(); buf.seek(0); return buf.getvalue()
def pdf_carnet_individual(dni):
    filas = _sql_al_full("a.dni=? AND a.activo=1", (dni,))
    if not filas: return None
    a = filas[0]; per = obtener_periodo_activo(); per_txt = per["nombre"] if per else str(ahora().year)
    return _pdf_carnet_individual_cached(a["dni"], a.get("nombres") or "", a.get("apellido_paterno") or "", a.get("apellido_materno") or "", a.get("grado") or "", a.get("seccion") or "", a.get("turno") or "", per_txt)
@st.cache_data(ttl=300, max_entries=256)
def _pdf_carnet_alumno_cached(dni, nombres, ap_p, ap_m, grado, seccion, turno, per_txt):
    return _render_carnets([{"dni": dni, "nombres": nombres, "apellido_paterno": ap_p, "apellido_materno": ap_m, "grado": grado, "seccion": seccion, "turno": turno}])
def pdf_carnet_alumno(dni):
    filas = _sql_al_full("a.dni=? AND a.activo=1", (dni,))
    if not filas: return None
    a = filas[0]; per = obtener_periodo_activo(); per_txt = per["nombre"] if per else str(ahora().year)
    return _pdf_carnet_alumno_cached(a["dni"], a.get("nombres") or "", a.get("apellido_paterno") or "", a.get("apellido_materno") or "", a.get("grado") or "", a.get("seccion") or "", a.get("turno") or "", per_txt)
def generar_pdf_tabla_ancha(df, titulo, subtitulo=None, fuente_chica=False):
    from reportlab.lib import colors; from reportlab.lib.pagesizes import A4; from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle; from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle; from reportlab.lib.units import cm
    buf = BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=2*cm, leftMargin=2*cm, topMargin=2*cm, bottomMargin=2.5*cm); est = getSampleStyleSheet()
    e_tit, e_sub = ParagraphStyle('Titulo', parent=est['Heading1'], fontSize=16, textColor=colors.HexColor('#C4562A'), fontName='Helvetica-Bold'), ParagraphStyle('Sub', parent=est['Normal'], fontSize=10, textColor=colors.HexColor('#666666'))
    el = [_cabecera_pdf(f"<b>{_esc(titulo)}</b>", e_tit)] + ([Paragraph(_esc(subtitulo), e_sub)] if subtitulo else []) + [Paragraph(f"Generado hasta: {ahora().strftime('%Y-%m-%d %H:%M:%S')}", e_sub), Spacer(1, 12)]
    if not df.empty:
        datos, cw = [df.columns.tolist()] + df.astype(str).values.tolist(), [(5.5 if "auxiliar" in str(c).lower() else (1.8 if ("grado" in str(c).lower() or "seccion" in str(c).lower()) else 1.6)) * cm for c in df.columns]; tw = sum(cw)
        if tw < 17 * cm: cw[0] += (17 * cm) - tw
        elif tw > 17 * cm: cw = [(w / tw) * (17 * cm) for w in cw]
        fc, ff, pad = (7, 7, 3) if fuente_chica else (9, 8, 4); t = Table(datos, colWidths=cw, repeatRows=1)
        t.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, 0), fc), ("FONTSIZE", (0, 1), (-1, -1), ff), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor('#C4562A')), ("LINEBELOW", (0, 0), (-1, 0), 1.2, colors.HexColor('#C4562A')), ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E0E0E0")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("LEFTPADDING", (0, 0), (-1, -1), pad), ("RIGHTPADDING", (0, 0), (-1, -1), pad), ("TOPPADDING", (0, 0), (-1, -1), pad), ("BOTTOMPADDING", (0, 0), (-1, -1), pad), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")])])); el.append(t)
    else: el.append(Paragraph("Sin datos para mostrar.", e_sub))
    pie = _pdf_pie_cb(); doc.build(el, onFirstPage=pie, onLaterPages=pie); buf.seek(0); return buf.getvalue()
def pdf_resumen_alumno(idal):
    from reportlab.lib import colors; from reportlab.lib.pagesizes import A4; from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle; from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle; from reportlab.lib.units import cm
    d = perfil_alumno_datos(idal)
    if not d: return None
    al, buf = d["alumno"], BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=2*cm, leftMargin=2*cm, topMargin=2*cm, bottomMargin=2.5*cm); est = getSampleStyleSheet()
    e_tit, e_sub, e_lbl, e_blq = ParagraphStyle('Titulo', parent=est['Heading1'], fontSize=18, textColor=colors.HexColor('#C4562A'), fontName='Helvetica-Bold'), ParagraphStyle('Sub', parent=est['Normal'], fontSize=10, textColor=colors.HexColor('#666666')), ParagraphStyle('Label', parent=est['Normal'], fontSize=10, textColor=colors.HexColor('#444444'), fontName='Helvetica-Bold'), ParagraphStyle('Bloque', parent=est['Heading3'], fontSize=12, textColor=colors.HexColor('#C4562A'), spaceBefore=15, spaceAfter=8, fontName='Helvetica-Bold')
    n_aux = st.session_state.get("user", {}).get("nombres", "Sistema"); nombre = _nombre_completo(al)
    el = [_cabecera_pdf("<b>REPORTE INDIVIDUAL DE ASISTENCIA</b>", e_tit), Paragraph(f"Generado por: <b>{_esc(n_aux)}</b> | {ahora().strftime('%Y-%m-%d %H:%M:%S')}", e_sub), Spacer(1, 15)]
    t_al = Table([[Paragraph("Alumno:", e_lbl), Paragraph(_esc(nombre), e_sub)], [Paragraph("DNI:", e_lbl), Paragraph(_esc(al['dni']), e_sub)], [Paragraph("Grado:", e_lbl), Paragraph(f"{_esc(al['grado'])} {_esc(al['seccion'])} - Turno {_esc(al['turno'])}", e_sub)], [Paragraph("Apoderado:", e_lbl), Paragraph(f"{_esc(al.get('nombre_apoderado') or '-')} (Tel: {_esc(al.get('telefono_apoderado') or '-')})", e_sub)]], colWidths=[3*cm, 14*cm])
    t_al.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'TOP'), ('BOTTOMPADDING', (0, 0), (-1, -1), 6), ('LEFTPADDING', (0, 0), (-1, -1), 0)]))
    el += [t_al, Spacer(1, 20), Paragraph("<b>Resumen Estadístico</b>", e_tit), Spacer(1, 10)]
    t = Table([["Puntuales", "Tardanzas", "Faltas", "Reforzamiento", "Tard. Injust."], [d["total_puntuales"], d["total_tardanzas"], d["total_faltas"], d["total_ref_asistio"], d["tard_injust"]]], colWidths=[3.4*cm]*5)
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor('#C4562A')), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTNAME", (0, 1), (-1, -1), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, 0), 10), ("FONTSIZE", (0, 1), (-1, -1), 16), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#E0E0E0")), ("TOPPADDING", (0, 0), (-1, 0), 8), ("BOTTOMPADDING", (0, 0), (-1, 0), 8), ("TOPPADDING", (0, 1), (-1, 1), 15), ("BOTTOMPADDING", (0, 1), (-1, 1), 15), ("TEXTCOLOR", (0, 1), (0, 1), colors.HexColor("#2E7D32")), ("TEXTCOLOR", (1, 1), (1, 1), colors.HexColor("#F57F17")), ("TEXTCOLOR", (2, 1), (2, 1), colors.HexColor("#C62828")), ("TEXTCOLOR", (3, 1), (3, 1), colors.HexColor("#1565C0")), ("TEXTCOLOR", (4, 1), (4, 1), colors.HexColor("#C62828"))]))
    el.append(t); df_ast = d.get("asistencias")
    if df_ast is not None and not df_ast.empty:
        el.append(Paragraph("<b>Historial Detallado de Asistencias</b>", e_blq)); filas_t = [["Fecha", "Tipo", "Estado", "Observación"]]
        for _, r in df_ast.head(100).iterrows():
            t_str = f"Evento ({r['evento_nombre']})" if str(r['tipo']).lower() == "evento" and r.get("evento_nombre") else str(r['tipo']).capitalize()
            e_str = str(r['estado']); filas_t.append([fmt_date(r['fecha']), t_str, e_str, "-" if e_str == "Puntual" else ("Justificada" if r['justificada'] == 1 else "Sin justificar")])
        t_hist = Table(filas_t, colWidths=[3*cm, 5*cm, 4*cm, 5*cm], repeatRows=1)
        eh = [("BACKGROUND", (0, 0), (-1, 0), colors.HexColor('#F5F5F5')), ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor('#333333')), ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8), ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor('#E0E0E0')), ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#FAFAFA")])]
        cmap = {"Puntual": "#2E7D32", "Tardanza": "#F57F17", "Falta": "#C62828", "Permiso": "#1565C0"}
        for i in range(1, len(filas_t)):
            if filas_t[i][2] in cmap: eh.append(("TEXTCOLOR", (2, i), (2, i), colors.HexColor(cmap[filas_t[i][2]])))
        t_hist.setStyle(TableStyle(eh)); el.append(t_hist)
        if len(df_ast) > 100: el += [Spacer(1, 5), Paragraph(f"<i>Mostrando los últimos 100 registros de {len(df_ast)} en total. Para ver el historial completo, descargue el Excel.</i>", e_sub)]
    pie = _pdf_pie_cb(10); doc.build(el, onFirstPage=pie, onLaterPages=pie); buf.seek(0); return buf.getvalue()
def _estilo_ws_xlsx(ws):
    from openpyxl.styles import Font, PatternFill, Alignment
    ws.auto_filter.ref = ws.dimensions; fill, font, align = PatternFill(start_color="C4562A", end_color="C4562A", fill_type="solid"), Font(color="FFFFFF", bold=True), Alignment(horizontal="center", vertical="center")
    for cell in ws[1]: cell.fill, cell.font, cell.alignment = fill, font, align
    for col in ws.columns:
        mx = 0
        for cell in col:
            try: mx = max(mx, len(str(cell.value)))
            except Exception: pass
        ws.column_dimensions[col[0].column_letter].width = mx + 2
def df_a_xlsx(df, hoja="Datos"):
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w: df.to_excel(w, index=False, sheet_name=hoja); _estilo_ws_xlsx(w.book[hoja])
    buf.seek(0); return buf.getvalue()
def df_a_xlsx_multilhoja(hojas):
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as w:
        for n, df in hojas.items(): sn = n[:31]; df.to_excel(w, index=False, sheet_name=sn); _estilo_ws_xlsx(w.book[sn])
    buf.seek(0); return buf.getvalue()
def _hoja_faltaron_dia(fecha, ids_secs):
    todos_just, todos_injust, fd = [], [], to_date(fecha)
    ids_lim = [int(x) for x in ids_secs if x is not None]
    if ids_lim:
        ph = ",".join("?" * len(ids_lim))
        sec_map = {sid: _get_sec(sid) for sid in ids_lim}
        rows = _cur_all(f"SELECT a.seccion_id,COALESCE(ast.justificada,0) AS justificada,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno FROM alumnos a JOIN asistencias ast ON ast.alumno_id=a.id WHERE a.seccion_id IN ({ph}) AND a.activo=1 AND ast.fecha=? AND ast.tipo='clases' AND ast.estado='Falta' ORDER BY a.apellido_paterno,a.apellido_materno", tuple(ids_lim) + (fd,))
        por_sec = {}
        for r in rows: por_sec.setdefault(r["seccion_id"], []).append(r)
        for idsec in ids_lim:
            sec = sec_map.get(idsec)
            if not sec: continue
            gs = f"{sec['grado']} {sec['seccion']}"
            for r in por_sec.get(idsec, []):
                (todos_just if int(r["justificada"] or 0) == 1 else todos_injust).append({"Grado": gs, "Alumno": r["Alumno"]})
    filas = [{"J_Grado": todos_just[i]["Grado"] if i < len(todos_just) else "", "J_Alumno": todos_just[i]["Alumno"] if i < len(todos_just) else "", "F_Grado": todos_injust[i]["Grado"] if i < len(todos_injust) else "", "F_Alumno": todos_injust[i]["Alumno"] if i < len(todos_injust) else ""} for i in range(max(len(todos_just), len(todos_injust)))]
    cols = ["Grado/Secc.", "Apellidos y Nombres (JUST)", "Grado/Secc. ", "Apellidos y Nombres (INJUST)"]
    return [(f"FALTAS DEL DIA {fecha}   | JUSTIFICADAS: {len(todos_just)}   | INJUSTIFICADAS: {len(todos_injust)}", pd.DataFrame(filas).rename(columns={"J_Grado": cols[0], "J_Alumno": cols[1], "F_Grado": cols[2], "F_Alumno": cols[3]}) if filas else pd.DataFrame(columns=cols))]
def _generar_hojas_diario(fecha, ids_secs):
    hojas, fd = {}, to_date(fecha)
    ids_lim = [int(x) for x in ids_secs if x is not None]
    if not ids_lim: return {"ALUMNOS QUE FALTARON": _hoja_faltaron_dia(fecha, [])}
    ph = ",".join("?" * len(ids_lim))
    df_cl_all = leer_df(f"SELECT a.seccion_id,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'') AS Apellidos,a.nombres AS Nombres,CASE WHEN ast.estado IS NULL THEN '-' WHEN ast.estado='Puntual' THEN 'P' WHEN ast.estado='Tardanza' THEN 'T' WHEN ast.estado='Permiso' THEN 'PERMISO' WHEN ast.estado='Falta' AND ast.justificada=1 THEN 'J' WHEN ast.estado='Falta' THEN 'F' ELSE ast.estado END AS Estado FROM alumnos a LEFT JOIN asistencias ast ON ast.alumno_id=a.id AND ast.fecha=? AND ast.tipo IN ('clases','evento') WHERE a.seccion_id IN ({ph}) AND a.activo=1 ORDER BY a.apellido_paterno,a.apellido_materno", (fd,) + tuple(ids_lim))
    df_rf_all = leer_df(f"SELECT a.seccion_id,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'') AS Apellidos,a.nombres AS Nombres,'Vino' AS Estado,COALESCE(ast.hora,'') AS Hora FROM alumnos a JOIN asistencias ast ON ast.alumno_id=a.id WHERE a.seccion_id IN ({ph}) AND a.activo=1 AND ast.fecha=? AND ast.tipo='reforzamiento' AND ast.estado='Asistio' ORDER BY a.apellido_paterno", tuple(ids_lim) + (fd,))
    for idsec in ids_lim:
        sec = _get_sec(idsec)
        if not sec: continue
        df_cl = df_cl_all[df_cl_all["seccion_id"] == idsec].drop(columns=["seccion_id"]).reset_index(drop=True) if not df_cl_all.empty else pd.DataFrame(columns=["Apellidos", "Nombres", "Estado"])
        if not df_cl.empty: df_cl.insert(0, "N", range(1, len(df_cl) + 1))
        df_rf = df_rf_all[df_rf_all["seccion_id"] == idsec].drop(columns=["seccion_id"]).reset_index(drop=True) if not df_rf_all.empty else pd.DataFrame(columns=["Apellidos", "Nombres", "Estado", "Hora"])
        if not df_rf.empty: df_rf.insert(0, "N", range(1, len(df_rf) + 1))
        hojas[f"{sec['grado']} {sec['seccion']} - {sec['turno']}"] = [("ASISTENCIA DE CLASES   (P=Puntual | T=Tardanza | J=Falta just. | F=Falta | PERMISO=azul)", df_cl), ("ALUMNOS QUE VINIERON A REFORZAMIENTO", df_rf)]
    return {"ALUMNOS QUE FALTARON": _hoja_faltaron_dia(fecha, ids_lim), **hojas}
def _generar_hojas_mensual(mes, año, ids_secs):
    hojas, ult = {}, monthrange(año, mes)[1]; ini, fin = date(año, mes, 1), date(año, mes, ult)
    de_mes = {datetime.strptime(r["fecha"], "%Y-%m-%d").date() if isinstance(r["fecha"], str) else r["fecha"] for r in _cur_all("SELECT fecha FROM dias_especiales WHERE fecha BETWEEN ? AND ? AND activo=1 AND tipo='evento'", (ini, fin))}
    for idsec in ids_secs:
        sec = _get_sec(idsec)
        if not sec: continue
        dias = [date(año, mes, d) for d in range(1, ult + 1) if not (date(año, mes, d).weekday() >= 5 and date(año, mes, d) not in de_mes)]
        df_al = leer_df("SELECT a.id AS alumno_id,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'') AS apellidos,a.nombres FROM alumnos a WHERE a.seccion_id=? AND a.activo=1 ORDER BY a.apellido_paterno", (idsec,))
        if df_al.empty: continue
        asis, ref_map = {}, {}
        with cursor() as (con, cur):
            cur.execute("SELECT alumno_id,fecha,estado,justificada FROM asistencias WHERE fecha BETWEEN ? AND ? AND tipo='clases' AND alumno_id IN (SELECT id FROM alumnos WHERE seccion_id=?)", (ini, fin, idsec))
            for r in cur.fetchall(): asis[(r["alumno_id"], fmt_date(r["fecha"]))] = "F" if r["estado"] == "Falta" else "P"
            cur.execute("SELECT alumno_id,fecha FROM asistencias WHERE fecha BETWEEN ? AND ? AND tipo='reforzamiento' AND estado='Asistio' AND alumno_id IN (SELECT id FROM alumnos WHERE seccion_id=?)", (ini, fin, idsec))
            for r in cur.fetchall(): ref_map.setdefault(r["alumno_id"], []).append(fmt_date(r["fecha"]))
        filas, dl = [], ["Lun", "Mar", "Mie", "Jue", "Vie", "Sab", "Dom"]
        for _, al in df_al.iterrows():
            fila, tp, tf = {"Apellidos": al["apellidos"], "Nombres": al["nombres"]}, 0, 0
            for d in dias:
                est = asis.get((al["alumno_id"], d.strftime("%Y-%m-%d")), "-"); fila[dl[d.weekday()] + " " + str(d.day).zfill(2)] = est
                if est == "P": tp += 1
                elif est == "F": tf += 1
            fila["Total P"], fila["Total F"] = tp, tf; filas.append(fila)
        df_cal = pd.DataFrame(filas); cols_b = ["Apellidos", "Nombres"]
        df_cal = df_cal[cols_b + [c for c in df_cal.columns if c not in cols_b and not c.startswith("Total")] + ["Total P", "Total F"]]
        ff = [x for x in [{"Apellidos": al["apellidos"], "Nombres": al["nombres"], "Faltas en el mes": sum(1 for d in dias if asis.get((al["alumno_id"], d.strftime("%Y-%m-%d"))) == "F")} for _, al in df_al.iterrows()] if x["Faltas en el mes"] > 0]
        fr = [{"Apellidos": al["apellidos"], "Nombres": al["nombres"], "Veces que vino": len(ref_map.get(al["alumno_id"], []))} for _, al in df_al.iterrows() if ref_map.get(al["alumno_id"])]
        hojas[f"{sec['grado']} {sec['seccion']} - {sec['turno']}"] = [("CALENDARIO DEL MES", df_cal), ("CONTEO DE FALTAS (solo los que faltaron)", pd.DataFrame(ff) if ff else pd.DataFrame(columns=["Apellidos", "Nombres", "Faltas en el mes"])), ("REFORZAMIENTO (solo los que vinieron)", pd.DataFrame(fr) if fr else pd.DataFrame(columns=["Apellidos", "Nombres", "Veces que vino"]))]
    return hojas
@st.cache_data(ttl=30)
def _conteo_alumnos_secciones():
    return {r["seccion_id"]: r["n"] for r in _cur_all("SELECT seccion_id,COUNT(*) AS n FROM alumnos WHERE activo=1 GROUP BY seccion_id")}
@st.cache_data(ttl=120)
def _conteo_secciones_por_grado():
    return {r["grado_id"]: r["n"] for r in _cur_all("SELECT grado_id,COUNT(*) AS n FROM secciones GROUP BY grado_id")}
def _selector_grado_seccion(clave, titulo="Elige el grado", rerun_scope="app"):
    if (idsec := st.session_state.get(clave + "_idsec")): return idsec
    if (idg := st.session_state.get(clave + "_grado")):
        g = next((x for x in listar_grados() if x["id"] == idg), None)
        if not g: st.session_state.pop(clave + "_grado", None); _do_rerun(rerun_scope); return None
        if st.button("Regresar a grados", key=clave + "_volver_g", icon=":material/arrow_back:"): st.session_state.pop(clave + "_grado", None); _do_rerun(rerun_scope)
        st.subheader(f"Secciones de {g['nombre']}", icon=":material/grid_view:")
        secs, cnt = secciones_por_grado(g["id"]), _conteo_alumnos_secciones()
        if not secs: st.info("Sin secciones.", icon=":material/info:"); return None
        if (sel := _botones_lista(secs, lambda s: f"{s['nombre']} ({cnt.get(s['id'], 0)})", lambda s: f"{clave}_s_{s['id']}", 3)):
            st.session_state[clave + "_idsec"] = sel["id"]; _do_rerun(rerun_scope)
        return None
    st.subheader(titulo, icon=":material/school:"); grados = listar_grados()
    if not grados: st.info("No hay grados.", icon=":material/info:"); return None
    cnt_g = _conteo_secciones_por_grado()
    if (sel_g := _botones_lista(grados, lambda g: f"{g['nombre']} ({cnt_g.get(g['id'], 0)})", lambda g: f"{clave}_g_{g['id']}", 3)):
        st.session_state[clave + "_grado"] = sel_g["id"]; _do_rerun(rerun_scope)
    return None
def _selector_alumno_lista(clave, idsec, on_click_key, rerun_scope="app"):
    sec = _get_sec(idsec)
    if not sec: st.warning("Sección no encontrada.", icon=":material/warning:"); _reset_selector(clave); _do_rerun(rerun_scope); return None
    if st.button("Regresar a secciones", key=clave + "_volver_s", icon=":material/arrow_back:"): st.session_state.pop(clave + "_idsec", None); st.session_state.pop(on_click_key, None); _do_rerun(rerun_scope)
    st.subheader(f"{sec['grado']} {sec['seccion']} — Turno {sec['turno']}", icon=":material/groups:"); df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos.", icon=":material/info:"); return None
    st.caption(f"{len(df)} alumnos. Selecciona un estudiante.")
    for _, al in df.iterrows():
        if st.button(al["nombre_completo"], use_container_width=True, key=f"{clave}_al_{al['id']}", icon=":material/person:"): st.session_state[on_click_key] = al["id"]; _do_rerun(rerun_scope)
    idal = st.session_state.get(on_click_key); return _get_al(idal) if idal else None
def _selector_alumno_accion(clave, idsec, texto_boton, key_boton, on_click_key, rerun_scope="app"):
    sec = _get_sec(idsec)
    if not sec: st.warning("Sección no encontrada.", icon=":material/warning:"); _reset_selector(clave); _do_rerun(rerun_scope); return None
    if st.button("Regresar a secciones", key=clave + "_volver_s", icon=":material/arrow_back:"): st.session_state.pop(clave + "_idsec", None); st.session_state.pop(on_click_key, None); _do_rerun(rerun_scope)
    st.subheader(f"{sec['grado']} {sec['seccion']} — Turno {sec['turno']}", icon=":material/groups:"); df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos.", icon=":material/info:"); return None
    st.caption(f"{len(df)} alumnos. Selecciona '{texto_boton}'.")
    for _, al in df.iterrows():
        c1, c2 = st.columns([5, 1]); c1.markdown(f"<div style='padding:8px 0;font-size:15px;'>{_esc(al['nombre_completo'])}</div>", unsafe_allow_html=True)
        if c2.button(texto_boton, key=f"{key_boton}_{al['id']}", use_container_width=True, icon=":material/arrow_forward:"): st.session_state[on_click_key] = al["id"]; _do_rerun(rerun_scope)
    idal = st.session_state.get(on_click_key); return _get_al(idal) if idal else None
def _reset_selector(clave, on_click_key=None):
    for k in (clave + "_idsec", clave + "_grado"): st.session_state.pop(k, None)
    if on_click_key: st.session_state.pop(on_click_key, None)
def _puerta_puede_operar(fecha):
    fs = fmt_date(fecha); fer_desc = _feriado_hoy_info(fs)
    if fer_desc is not None: return False, f"Feriado / sin clases: {fer_desc}.", None
    try: fd_chk = fecha if isinstance(fecha, date) and not isinstance(fecha, datetime) else datetime.strptime(fs, "%Y-%m-%d").date()
    except Exception: fd_chk = None
    if es_fin_de_semana(fd_chk) and not _eventos_del_dia(fs): return False, "Hoy no es día laboral.", None
    return True, "", None
def _puerta_estado_asistencia(fecha):
    ok, msg, _ = _puerta_puede_operar(fecha)
    if not ok: return False, msg, [], []
    ha, eventos = hora_corta(), _eventos_del_dia(fmt_date(fecha))
    ta = [{"turno": t["nombre"], "ventana": v["nombre"]} for t in listar_turnos() for v in listar_ventanas(t["id"]) if v["hora_apertura"] <= ha <= v["hora_cierre"]]
    for ev in eventos:
        ap = ev.get("hora_entrada")
        if ap:
            hh, mm = map(int, ap.split(":"))
            ci = (datetime(2000, 1, 1, hh, mm) + timedelta(hours=HORAS_CIERRE_EVENTO)).strftime("%H:%M")
            if ap <= ha <= ci: ta.append({"turno": ev["turno"], "ventana": f"Evento: {ev['descripcion']}"})
    return True, "", eventos, ta
def _puerta_escanear(usuario, fecha, scan_res=None, render_scanner=True, estado_asist=None):
    ok, msg, eventos, ta = estado_asist if estado_asist is not None else _puerta_estado_asistencia(fecha)
    if not ok: (st.info if "Feriado" in msg else st.warning)(msg, icon=":material/event_busy:"); return
    for ev in eventos:
        st.info(f"Evento: **{ev['descripcion']}** — entrada {fmt_time(ev['hora_entrada'])} — {ev['turno']} — {ev['alcance']}", icon=":material/event:")
    if not ta: st.info("No hay ventanas activas en este momento.", icon=":material/schedule:"); return
    if "puerta_qr_mount" not in st.session_state: st.session_state["puerta_qr_mount"] = 0
    escaner_qr_continuo(key=f"puerta_qr_{st.session_state['puerta_qr_mount']}", scan_res=scan_res, render_scanner=render_scanner)
def _pm_procesar_resultado(ok, tipo, msg, extra):
    if tipo == "PREGUNTA_PSICO": return False
    tp = "error" if tipo in ("BLOQUEADO", "ERROR") else ("warning" if tipo == "TARDANZA" else "success")
    ic = ":material/block:" if tipo == "BLOQUEADO" else (":material/error:" if tipo == "ERROR" else (":material/schedule:" if tipo == "TARDANZA" else ":material/check_circle:"))
    al_toe = (extra or {}).get("alerta_toe") or []
    txt = msg + (" | " + " / ".join(al_toe) if al_toe else "")
    st.session_state["_pm_aviso"] = {"msg": txt, "tipo": tp, "icon": ic}
    return True
_PM_BTN_CSS = """<style>[class*="st-key-pm_ok_"] button,[class*="st-key-pm_ok_"] button:disabled{background:#16A34A!important;border-color:#15803D!important;color:#FFF!important;opacity:1!important;cursor:default!important;font-weight:700!important}[class*="st-key-pm_td_"] button,[class*="st-key-pm_td_"] button:disabled{background:#FACC15!important;border-color:#EAB308!important;color:#111827!important;opacity:1!important;cursor:default!important;font-weight:700!important}[class*="st-key-pm_rf_"] button,[class*="st-key-pm_rf_"] button:disabled{background:#2563EB!important;border-color:#1D4ED8!important;color:#FFF!important;opacity:1!important;cursor:default!important;font-weight:700!important}[class*="st-key-pm_bk_"] button,[class*="st-key-pm_bk_"] button:disabled{background:#DC2626!important;border-color:#B91C1C!important;color:#FFF!important;opacity:1!important;font-weight:700!important}[class*="st-key-pm_ot_"] button,[class*="st-key-pm_ot_"] button:disabled{background:#475569!important;border-color:#334155!important;color:#FFF!important;opacity:1!important;cursor:default!important;font-weight:700!important}</style>"""
def _puerta_manual_alumnos(idsec, usuario, rerun_scope="fragment"):
    sec = _get_sec(idsec)
    if not sec: st.warning("Sección no encontrada.", icon=":material/warning:"); return
    if st.button("Regresar a secciones", key="pm_volver_s", icon=":material/arrow_back:"):
        st.session_state.pop("pm_sel_idsec", None); st.session_state.pop("_pm_aviso", None); st.session_state.pop("_pm_psico_pendiente", None); _do_rerun(rerun_scope)
    st.markdown(_PM_BTN_CSS, unsafe_allow_html=True)
    st.subheader(f"{sec['grado']} {sec['seccion']} — Turno {sec['turno']}", icon=":material/groups:")
    _render_flash("_pm_aviso", banner=True)
    if (pend := st.session_state.get("_pm_psico_pendiente")):
        st.warning(f"**{pend['nombre']}** está llegando después de las 08:00 AM. ¿Viene de cita psicológica?", icon=":material/psychology:")
        cp1, cp2 = st.columns(2)
        for col, lbl, afir, kf, kw in [(cp1, "Sí, es de psicología", True, "pm_psico_si", {"type": "primary"}), (cp2, "No, marcar tardanza", False, "pm_psico_no", {})]:
            if col.button(lbl, key=kf, use_container_width=True, **kw):
                st.session_state["_psico_preguntar"], st.session_state["_psico_dni"], st.session_state["_psico_afirmativo"] = True, pend["dni"], afir
                st.session_state.pop("_pm_psico_pendiente", None)
                ok_p, tp_p, msg_p, ext_p = registrar_entrada(pend["dni"], usuario, origen="manual")
                _pm_procesar_resultado(ok_p, tp_p, msg_p, ext_p); _do_rerun(rerun_scope)
    df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos.", icon=":material/info:"); return
    fd, fd_s = hoy_date(), hoy_str()
    asis_map, asis_tipos, bloq_set, susp_map, perm_set = {}, {}, set(), {}, set()
    with cursor() as (con, cur):
        for r in cur.execute("SELECT ast.alumno_id,ast.tipo,ast.estado,ast.hora FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id WHERE a.seccion_id=? AND a.activo=1 AND ast.fecha=?", (idsec, fd)).fetchall():
            aid, hr_f = r["alumno_id"], fmt_time(r["hora"])
            asis_tipos.setdefault(aid, {})[r["tipo"]] = (r["estado"], hr_f)
            prev = asis_map.get(aid)
            if not prev or r["tipo"] in ("clases", "evento"): asis_map[aid] = (r["tipo"], r["estado"], hr_f)
        for r in cur.execute("SELECT b.alumno_id FROM bloqueos b JOIN alumnos a ON b.alumno_id=a.id WHERE a.seccion_id=? AND a.activo=1 AND b.activo=1", (idsec,)).fetchall(): bloq_set.add(r["alumno_id"])
        for r in cur.execute("SELECT s.alumno_id,s.tipo FROM suspensiones s JOIN alumnos a ON s.alumno_id=a.id WHERE a.seccion_id=? AND a.activo=1 AND s.activo=1 AND (s.tipo!='Suspension Temporal' OR s.fecha_fin IS NULL OR s.fecha_fin>=?)", (idsec, fd_s)).fetchall(): susp_map[r["alumno_id"]] = r["tipo"]
        for r in cur.execute("SELECT p.alumno_id FROM permisos p JOIN alumnos a ON p.alumno_id=a.id WHERE a.seccion_id=? AND a.activo=1 AND p.activo=1 AND p.fecha_inicio<=? AND p.fecha_fin>=?", (idsec, fd, fd)).fetchall(): perm_set.add(r["alumno_id"])
    v_act = ventana_activa_para_alumno(sec["turno_id"], fd_s, idsec) if sec.get("turno_id") else None
    tipo_act = ((VENT_CLASES if v_act.get("contar_como_clases") else TIPO_ASIST_EVENTO) if (v_act.get("es_evento") and v_act["tipo"] == VENT_CLASES) else v_act["tipo"]) if v_act else None
    marcados = sum(1 for _, a_row in df.iterrows() if a_row["id"] in asis_map)
    st.caption(f"**{len(df)} alumnos** · Marcados hoy: **{marcados}/{len(df)}** · Haz clic en Marcar al ingresar.")
    for _, al in df.iterrows():
        aid = al["id"]; c1, c2, c3 = st.columns([4, 1.8, 1.8])
        c1.markdown(f"<div style='padding:8px 0;font-size:15px;'>{_esc(al['nombre_completo'])}</div>", unsafe_allow_html=True)
        t_map = asis_tipos.get(aid, {})
        if tipo_act and tipo_act in t_map: reg_act = (tipo_act, *t_map[tipo_act])
        elif tipo_act and sec.get("turno") == "Tarde" and tipo_act != VENT_REF and ("clases" in t_map or "evento" in t_map):
            tk = "clases" if "clases" in t_map else "evento"; reg_act = (tk, *t_map[tk])
        else: reg_act = asis_map.get(aid) if not tipo_act else None
        if aid in susp_map: st_txt = f":red[{susp_map[aid]}]"
        elif aid in bloq_set: st_txt = ":red[Bloqueado]"
        elif reg_act:
            _, est_a, hr_a = reg_act
            if est_a == PUNTUAL: st_txt = f":green[Puntual {hr_a}]"
            elif est_a == TARDANZA: st_txt = f":orange[Tardanza {hr_a}]"
            elif est_a == PERMISO: st_txt = ":blue[Permiso]"
            elif est_a == REF_ASISTIO: st_txt = f":blue[Reforz. {hr_a}]"
            else: st_txt = f"{est_a} {hr_a}"
        elif aid in perm_set: st_txt = ":blue[Con permiso]"
        elif aid in asis_map:
            _, est_p, hr_p = asis_map[aid]; st_txt = f":blue[{est_p} {hr_p}]"
        else: st_txt = ":gray[Sin marcar]"
        c2.markdown(f"<div style='padding:8px 0;font-size:13px;'>{_esc(st_txt)}</div>", unsafe_allow_html=True)
        b_lbl, b_key, b_ic, b_dis, b_tp = "Marcar", f"pm_go_{aid}", ":material/how_to_reg:", False, "primary"
        if aid in susp_map or aid in bloq_set:
            b_lbl, b_key, b_ic, b_tp = ("Suspendido" if aid in susp_map else "Bloqueado"), f"pm_bk_{aid}", ":material/block:", "secondary"
        elif reg_act:
            _, est_a, hr_a = reg_act; b_dis, b_tp = True, "secondary"
            if est_a == PUNTUAL: b_lbl, b_key, b_ic = f"Puntual {hr_a}", f"pm_ok_{aid}", ":material/check_circle:"
            elif est_a == TARDANZA: b_lbl, b_key, b_ic = f"Tardanza {hr_a}", f"pm_td_{aid}", ":material/schedule:"
            elif est_a == PERMISO: b_lbl, b_key, b_ic = "Permiso", f"pm_rf_{aid}", ":material/event_available:"
            elif est_a == REF_ASISTIO: b_lbl, b_key, b_ic = f"Reforz. {hr_a}", f"pm_rf_{aid}", ":material/check_circle:"
            else: b_lbl, b_key, b_ic = est_a, f"pm_ot_{aid}", ":material/info:"
        if c3.button(b_lbl, key=b_key, use_container_width=True, type=b_tp, icon=b_ic, disabled=b_dis):
            ok, tipo, msg, extra = registrar_entrada(al["dni"], usuario, origen="manual")
            if tipo == "PREGUNTA_PSICO":
                st.session_state["_pm_psico_pendiente"] = {"dni": al["dni"], "nombre": al["nombre_completo"]}
                st.session_state["_pm_aviso"] = {"msg": f"{al['nombre_completo']}: confirma arriba si viene de psicología.", "tipo": "warning", "icon": ":material/psychology:"}
            else:
                _pm_procesar_resultado(ok, tipo, msg, extra)
            _do_rerun(rerun_scope)
@st.fragment
def _puerta_manual(usuario, fecha):
    ok, msg, eventos, ta = _puerta_estado_asistencia(fecha)
    if not ok: (st.info if "Feriado" in msg else st.warning)(msg, icon=":material/event_busy:"); return
    for ev in eventos:
        st.info(f"Evento: **{ev['descripcion']}** — entrada {fmt_time(ev['hora_entrada'])} — {ev['turno']} — {ev['alcance']}", icon=":material/event:")
    if not ta: st.info("No hay ventanas activas en este momento.", icon=":material/schedule:"); return
    st.caption("Ventanas activas: " + " | ".join([f"{t['turno']} ({t['ventana']})" for t in ta]))
    st.warning("El modo manual es solo para emergencias.", icon=":material/warning:")
    if (idsec := _selector_grado_seccion("pm_sel", "Elige el grado", rerun_scope="fragment")): _puerta_manual_alumnos(idsec, usuario, rerun_scope="fragment")
@st.fragment
def _buscador_rapido_puerta():
    with st.expander("Buscador rápido de alumnos", expanded=False, icon=":material/search:"):
        busqueda = st.text_input("Nombre o DNI del alumno", placeholder="Ej: Carlos o 74105299", key="busqueda_puerta")
        if busqueda:
            df_res = buscar_alumnos(busqueda, limite=5)
            if df_res.empty: st.warning("Sin coincidencias.", icon=":material/person_search:")
            else:
                for _, al in df_res.iterrows():
                    sanc = _sancion_activa_alumno(al["id"])
                    if sanc and sanc["tipo"] in ("Suspension Temporal", "Separacion Definitiva"):
                        st.error(f"**{al['nombre_completo']}** - {sanc['tipo'].upper()} ({sanc.get('fecha_fin') or 'Vigente'}): {sanc['motivo']}", icon=":material/gavel:")
                    ast = _cur_one("SELECT estado,hora FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo IN ('clases','evento') ORDER BY hora DESC LIMIT 1", (al["id"], hoy_date()))
                    if ast:
                        est, h = ast["estado"], fmt_time(ast["hora"])
                        if est == "Puntual": st.success(f"**{al['nombre_completo']}** - Asistió PUNTUAL a las {h}", icon=":material/check_circle:")
                        elif est == "Tardanza": st.warning(f"**{al['nombre_completo']}** - Asistió con TARDANZA a las {h}", icon=":material/schedule:")
                        elif est == "Permiso": st.info(f"**{al['nombre_completo']}** - Tiene PERMISO registrado hoy", icon=":material/event_available:")
                        elif est == "Falta": st.error(f"**{al['nombre_completo']}** - FALTÓ hoy", icon=":material/cancel:")
                    elif alumno_bloqueado(al["id"]): st.error(f"**{al['nombre_completo']}** - ESTÁ BLOQUEADO. Retener y derivar a Dirección.", icon=":material/block:")
                    else: st.info(f"**{al['nombre_completo']}** - Aún no tiene registro de asistencia hoy.", icon=":material/hourglass_empty:")
def _escaner_toe_o_consulta(modo, cam_activa, usuario, scan_res=None, render_scanner=True):
    if cam_activa:
        res = qr_scanner(key=f"qr_puerta_{st.session_state.get('puerta_qr_mount', 0)}", on_scan=lambda: None) if render_scanner else scan_res
        if res is not None and getattr(res, "qr_dni", None):
            dni, ult = str(res.qr_dni).strip(), st.session_state.get("_toe_ult_qr", {})
            if not (ult.get("dni") == dni and (time.time() - ult.get("ts", 0)) < 3.0):
                st.session_state["_toe_ult_qr"] = {"dni": dni, "ts": time.time()}
                if (al_f := _buscar_alumno_por_dni(dni)):
                    st.session_state["_toe_scan_al_id"] = al_f["id"]
                    _emitir_feedback_qr("puntual", "ENCONTRADO", _qr_nombre_corto(al_f), ov_kind="puntual")
                else:
                    st.error(f"DNI {dni} no encontrado.", icon=":material/error:")
                    _emitir_feedback_qr("error", "NO ENCONTRADO", f"DNI {dni}", ov_kind="error")
    else:
        st.info("Cámara apagada. Activa el interruptor para escanear QR o busca por DNI/nombre abajo.", icon=":material/videocam_off:")
    with st.expander("Buscar alumno manualmente", expanded=not cam_activa, icon=":material/person_search:"):
        b_txt = st.text_input("Nombre o DNI del alumno", key="toe_cam_busq", placeholder="Ej: 74105299")
        if b_txt:
            df_b = buscar_alumnos(b_txt, limite=8)
            if df_b.empty: st.warning("Sin coincidencias.", icon=":material/search_off:")
            else:
                ops = {f"{r['nombre_completo']} ({r['grado']} {r['seccion']} - DNI {r['dni']})": int(r["id"]) for _, r in df_b.iterrows()}
                sel_b = st.selectbox("Selecciona alumno", list(ops.keys()), key="toe_cam_sel")
                if st.button("Cargar alumno", key="toe_cam_cargar", type="primary", icon=":material/person:", use_container_width=True): st.session_state["_toe_scan_al_id"] = ops[sel_b]; st.rerun()
    al_id = st.session_state.get("_toe_scan_al_id")
    if not al_id: st.caption("Escanea el carnet QR de un estudiante para continuar."); return
    al = _get_al(al_id)
    if not al: st.session_state.pop("_toe_scan_al_id", None); return
    c_top1, c_top2 = st.columns([4, 1])
    c_top1.success(f"Alumno: **{_nombre_completo(al)}** — {al['grado']} {al['seccion']} (DNI {al['dni']})", icon=":material/badge:")
    if c_top2.button("Limpiar / Otro", key="toe_limpiar_scan", icon=":material/refresh:", use_container_width=True):
        st.session_state.pop("_toe_scan_al_id", None); st.session_state.pop("_toe_cam_ultimo_res", None); st.rerun()
    r_toe = _resumen_toe_alumno(al["id"])
    if modo == "Incidencia":
        _render_alertas_toe(_alertas_disciplinarias_qr(al["id"], r_toe=r_toe))
        _render_form_incidencia(al, usuario, kp="toe_cam", r_toe=r_toe)
    else:
        _perfil_alumno(al["id"], desde_escaner=True)
def vista_puerta():
    if not (usuario := _req_rol("Admin", "Auxiliar")): return
    fecha = hoy_str()
    try: _control_faltas()
    except Exception as e: log.warning(f"No se pudieron procesar faltas: {e}")
    _hud("Control de Puerta", f"Escáner en vivo · {hora_corta()}", icon="qr_code_scanner", badge=fecha)
    modos_disp = ["Asistencia", "Incidencia", "Consulta Perfil", "Manual (Asistencias)"]
    modos_ui = {"Asistencia": ":green[:material/qr_code_scanner:] **Asistencia**", "Incidencia": ":red[:material/gavel:] **Incidencia**", "Consulta Perfil": ":blue[:material/badge:] **Perfil**", "Manual (Asistencias)": ":orange[:material/edit_note:] **Manual**"}
    st.markdown("""<style>[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"],.st-key-puerta_modo div[role="radiogroup"]{display:grid!important;grid-template-columns:repeat(4,minmax(0,1fr))!important;gap:8px!important;width:100%!important}@media (max-width:720px){[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"],.st-key-puerta_modo div[role="radiogroup"]{grid-template-columns:repeat(2,minmax(0,1fr))!important}}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label,.st-key-puerta_modo div[role="radiogroup"]>label{margin:0!important;padding:8px 10px!important;border-radius:10px!important;border:2px solid rgba(148,163,184,.3)!important;background:rgba(148,163,184,.06)!important;transition:all .15s ease!important;align-items:center!important;width:100%!important}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label p,.st-key-puerta_modo div[role="radiogroup"]>label p{font-size:1rem!important;font-weight:800!important;line-height:1.2!important;margin:0!important;display:flex!important;align-items:center!important;gap:6px!important}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label span[data-testid="stIconMaterial"],.st-key-puerta_modo div[role="radiogroup"]>label span[data-testid="stIconMaterial"]{font-size:1.3rem!important}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(1),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(1){border-color:rgba(34,197,94,.45)!important}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(2),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(2){border-color:rgba(239,68,68,.45)!important}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(3),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(3){border-color:rgba(56,189,248,.45)!important}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(4),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(4){border-color:rgba(245,158,11,.45)!important}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(1):has(input:checked),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(1):has(input:checked){border-color:#22C55E!important;background:rgba(34,197,94,.2)!important;box-shadow:0 0 0 1px #22C55E}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(2):has(input:checked),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(2):has(input:checked){border-color:#EF4444!important;background:rgba(239,68,68,.2)!important;box-shadow:0 0 0 1px #EF4444}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(3):has(input:checked),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(3):has(input:checked){border-color:#38BDF8!important;background:rgba(56,189,248,.2)!important;box-shadow:0 0 0 1px #38BDF8}[data-testid="stElementContainer"]:has(.puerta-radio-hook)+[data-testid="stElementContainer"] div[role="radiogroup"]>label:nth-of-type(4):has(input:checked),.st-key-puerta_modo div[role="radiogroup"]>label:nth-of-type(4):has(input:checked){border-color:#F59E0B!important;background:rgba(245,158,11,.2)!important;box-shadow:0 0 0 1px #F59E0B}.st-key-puerta_cam_activa label p{font-size:1rem!important;font-weight:800!important}</style>""", unsafe_allow_html=True)
    if st.session_state.get("puerta_modo") not in modos_disp: st.session_state["puerta_modo"] = "Asistencia"
    with st.container(border=True):
        c_mod, c_sw = st.columns([5, 1]); c_mod.markdown('<span class="puerta-radio-hook"></span>', unsafe_allow_html=True)
        modo = c_mod.radio("Modo", modos_disp, key="puerta_modo", horizontal=True, label_visibility="collapsed", format_func=lambda m: modos_ui.get(m, m))
        cam_activa = c_sw.toggle("Cámara", value=True, key="puerta_cam_activa") if modo != "Manual (Asistencias)" else False
    modo_ant = st.session_state.get("_ultimo_modo"); modo_cambio = (modo_ant is not None and modo_ant != modo)
    st.session_state["_ultimo_modo"], st.session_state["_ultimo_cam_activa"] = modo, cam_activa
    estado_asist = _puerta_estado_asistencia(fecha) if modo == "Asistencia" else None
    if modo == "Asistencia" and estado_asist and estado_asist[0] and estado_asist[3]:
        st.caption("Ventana activa: " + " | ".join([f"{t['turno']} ({t['ventana']})" for t in estado_asist[3]]))
    puede_cam = cam_activa and ((modo in ("Incidencia", "Consulta Perfil")) or (modo == "Asistencia" and bool(estado_asist and estado_asist[0] and estado_asist[3]) and not st.session_state.get("_qr_desbloqueo_exitoso")))
    with st.container():
        if puede_cam:
            scan_res = qr_scanner(key="puerta_qr_unico", on_scan=lambda: None, sound_event=st.session_state.pop("_qr_sonido_pendiente", None), overlay_event=st.session_state.pop("_qr_overlay_pendiente", None))
        else: scan_res = None
    if modo_cambio: scan_res = None
    with st.container():
        if modo == "Asistencia":
            if cam_activa or not (estado_asist and estado_asist[0] and estado_asist[3]): _puerta_escanear(usuario, fecha, scan_res=scan_res, render_scanner=False, estado_asist=estado_asist)
            else: st.info("Cámara apagada. Activa el interruptor 'Cámara' para reanudar el escaneo.", icon=":material/videocam_off:")
        elif modo in ("Incidencia", "Consulta Perfil"): _escaner_toe_o_consulta(modo, cam_activa, usuario, scan_res=scan_res, render_scanner=False)
        else: _puerta_manual(usuario, fecha)
    _buscador_rapido_puerta()
def vista_bloqueados():
    if not (usuario := _req_rol("Admin", "Direccion", "Auxiliar")): return
    _hud("Control de Bloqueados", "Retención por asistencia / tardanzas acumuladas", icon="block", badge="ASISTENCIA")
    df = listar_bloqueados()
    if df.empty: st.success("No hay alumnos bloqueados actualmente.", icon=":material/check_circle:"); return
    _kpis([("Alumnos Bloqueados", len(df)), ("Automáticos", int((df["origen"] == "automatico").sum())), ("Manuales", int((df["origen"] == "manual").sum()))])
    st.dataframe(df, use_container_width=True, hide_index=True)
    st.divider(); st.subheader("Desbloquear alumno", icon=":material/lock_open:")
    clave = "bloq_sel"; idsec = _selector_grado_seccion(clave, "Elige el grado del alumno a desbloquear")
    if not idsec: return
    al = _selector_alumno_accion(clave, idsec, texto_boton="Seleccionar", key_boton="bloq_sel_btn", on_click_key="bloq_al_sel_id")
    if not al: return
    bloq = alumno_bloqueado(al["id"])
    if not bloq:
        st.warning("Este alumno ya no está bloqueado.", icon=":material/info:")
        if st.button("Volver", key="bloq_volver_sin_bloqueo", icon=":material/arrow_back:"): _reset_selector(clave, "bloq_al_sel_id"); st.rerun()
        return
    with st.container(border=True):
        st.subheader(f"{_nombre_completo(al)}", icon=":material/person:")
        st.caption(f"DNI {al['dni']} · {al['grado']} {al['seccion']} · Turno {al['turno']}")
        st.info(f"Motivo: **{bloq['motivo']}** · Fecha: **{bloq['fecha_inicio']}**", icon=":material/info:")
    with st.expander("Historial completo de bloqueos", icon=":material/history:"): st.dataframe(historial_bloqueos_alumno(al["id"]), use_container_width=True, hide_index=True)
    motivo = st.text_input("Motivo de desbloqueo (obligatorio)", key=f"bloq_motivo_{al['id']}")
    if confirmar_accion(f"bloq_{al['id']}", "Desbloquear alumno", "¿Seguro de desbloquear a este alumno?", icon=":material/lock_open:"):
        if not motivo.strip(): st.error("El motivo es obligatorio.", icon=":material/error:")
        else: liberar_bloqueo(al["id"], usuario, motivo.strip()); _flash(f"Alumno {al['nombres']} desbloqueado.", "success", ":material/check_circle:"); _reset_selector(clave, "bloq_al_sel_id"); st.rerun()
    if st.button("Cancelar", key=f"bloq_cancel_{al['id']}", icon=":material/close:"): _reset_selector(clave, "bloq_al_sel_id"); st.rerun()
def vista_panel_direccion():
    if not _req_rol("Admin", "Direccion"): return
    try: _control_faltas()
    except Exception as e: log.warning(f"No se pudieron procesar faltas: {e}")
    fecha, turnos_info = hoy_str(), _turnos_para_panel()
    _hud("Centro de Mando — Dirección", f"Inteligencia de datos y telemetría escolar · {hora_corta()}", icon="monitoring", badge=fecha)
    if not turnos_info: st.info("No hay turnos configurados.", icon=":material/info:"); return
    c_tur, c_ref = st.columns([4, 1])
    etiquetas = [f"{i['turno']['nombre']} ({'EN CURSO' if i['estado'] == 'activo' else 'CERRADO'})" for i in turnos_info]
    sel = c_tur.radio("Turno", etiquetas, horizontal=True, key="panel_dir_turno", label_visibility="collapsed")
    if c_ref.button("Actualizar", key="refresh_panel", icon=":material/refresh:", use_container_width=True): procesar_faltas_parciales(); st.rerun()
    info = turnos_info[etiquetas.index(sel)]; turno, ventana, estado = info["turno"], info["ventana"], info["estado"]
    if estado == "activo": st.success(f"Turno **{turno['nombre']}** en curso — {ventana['nombre']} ({ventana['hora_apertura']} a {ventana['hora_cierre']})", icon=":material/sensors:")
    else: st.info(f"Turno **{turno['nombre']}** cerrado — {ventana['nombre']}", icon=":material/schedule:")
    m, cmap = metricas_dia_turno(fecha, turno["id"]), {"Puntuales": "#43A047", "Tardanzas": "#F59E0B", "Faltas": "#E53935"}
    _kpis([("Matriculados", m["total"]), ("Puntuales", m["puntuales"]), ("Tardanzas", m["tardanzas"]), ("Faltas", m["faltas"]), ("Bloqueados", m["bloqueados"]), ("Reforzamiento", m["ref_asistio"])])
    c_izq, c_der = st.columns(2)
    with c_izq:
        with st.container(border=True):
            df_pie = pd.DataFrame({"Estado": ["Puntuales", "Tardanzas", "Faltas"], "Cantidad": [m["puntuales"], m["tardanzas"], m["faltas"]]})
            if df_pie["Cantidad"].sum() == 0: st.info("Sin datos de asistencia para graficar hoy.", icon=":material/pie_chart:")
            else:
                fig_pie = px.pie(df_pie, names="Estado", values="Cantidad", color="Estado", hole=0.45, color_discrete_map=cmap, title=f"Distribución {turno['nombre']} (Hoy)")
                fig_pie.update_traces(textposition='inside', textinfo='percent+label'); fig_pie.update_layout(margin=dict(t=40, b=0, l=0, r=0)); st.plotly_chart(fig_pie, use_container_width=True)
    with c_der:
        with st.container(border=True):
            df_bar = pd.DataFrame([{"Turno": ti["turno"]["nombre"], "Puntuales": mt["puntuales"], "Tardanzas": mt["tardanzas"], "Faltas": mt["faltas"]} for ti in turnos_info for mt in [metricas_dia_turno(fecha, ti["turno"]["id"])]])
            if not df_bar.empty:
                fig_bar = px.bar(df_bar.melt(id_vars="Turno", var_name="Estado", value_name="Cantidad"), x="Turno", y="Cantidad", color="Estado", barmode="group", color_discrete_map=cmap, title="Comparativa por Turno")
                fig_bar.update_layout(margin=dict(t=40, b=0, l=0, r=0), xaxis_title="Turno", yaxis_title="Cantidad"); st.plotly_chart(fig_bar, use_container_width=True)
    c_tnd, c_rsg = st.columns(2)
    with c_tnd:
        with st.container(border=True):
            st.subheader("Tendencia de Tardanzas (5 días)", icon=":material/trending_up:")
            df_tend = leer_df("SELECT fecha,COUNT(*) as cantidad FROM tardanzas WHERE fecha>=? GROUP BY fecha ORDER BY fecha ASC", ((datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d"),))
            if not df_tend.empty:
                df_tend['fecha'] = df_tend['fecha'].astype(str); fig_line = px.area(df_tend, x="fecha", y="cantidad", color_discrete_sequence=["#E87B4A"])
                fig_line.update_traces(line_width=3, marker_size=8); fig_line.update_layout(margin=dict(t=15, b=0, l=0, r=0)); st.plotly_chart(fig_line, use_container_width=True)
            else: st.info("Sin suficientes datos históricos.", icon=":material/info:")
    with c_rsg:
        with st.container(border=True):
            st.subheader("Alumnos en Riesgo (3+ Faltas)", icon=":material/warning:")
            df_riesgo = leer_df("SELECT a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno,g.nombre AS Grado,s.nombre AS Seccion,COUNT(*) AS Faltas_Injustificadas FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE ast.estado='Falta' AND ast.justificada=0 AND ast.fecha>=? GROUP BY a.id HAVING COUNT(*)>=3 ORDER BY Faltas_Injustificadas DESC LIMIT 10", ((datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d"),))
            if not df_riesgo.empty: st.dataframe(df_riesgo, use_container_width=True, hide_index=True)
            else: st.success("Sin alumnos con 3+ faltas en los últimos 30 días.", icon=":material/check_circle:")
def _rep_dl_btns(hojas, base, kp):
    pdf, hx = generar_pdf_multilhoja(hojas, base.replace("_", " ")), {(n + "_" + tb)[:31]: df for n, b in hojas.items() for tb, df in b}
    c1, c2 = st.columns(2)
    c1.download_button("Descargar PDF", pdf, f"{base}.pdf", "application/pdf", key=f"rep_dl_{kp}_pdf", type="primary", icon=":material/picture_as_pdf:", use_container_width=True)
    if hx: c2.download_button("Descargar Excel", df_a_xlsx_multilhoja(hx), f"{base}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=f"rep_dl_{kp}_xlsx", icon=":material/table_view:", use_container_width=True)
def _rep_seleccionar_seccion(usuario):
    rol, permitidas = usuario["rol"], None
    if rol == "Auxiliar":
        permitidas = [f["seccion_id"] for f in _cur_all("SELECT seccion_id FROM auxiliar_secciones WHERE usuario_id=?", (usuario["id"],))]
        if not permitidas: st.info("No tienes secciones asignadas. Contacta al Admin.", icon=":material/info:"); return
    if st.session_state.get("rep_idsec"): _rep_pantalla_tipos(st.session_state["rep_idsec"]); return
    if (idg := st.session_state.get("rep_grado_sel")):
        g = next((x for x in listar_grados() if x["id"] == idg), None)
        if not g: st.session_state.pop("rep_grado_sel", None); st.rerun(); return
        if st.button("Regresar a grados", key="rep_volver_g", icon=":material/arrow_back:"): st.session_state.pop("rep_grado_sel", None); st.rerun()
        st.subheader(f"Secciones de {g['nombre']}", icon=":material/grid_view:")
        secs, cnt = [s for s in secciones_por_grado(g["id"]) if permitidas is None or s["id"] in permitidas], _conteo_alumnos_secciones()
        if not secs: st.info("No hay secciones visibles para este grado.", icon=":material/info:"); return
        if (sel_s := _botones_lista(secs, lambda s: f"{s['nombre']} ({cnt.get(s['id'], 0)})", lambda s: f"rep_s_{s['id']}", 3)):
            st.session_state["rep_idsec"] = sel_s["id"]; st.rerun()
        return
    st.subheader("Elige el grado", icon=":material/school:")
    if rol == "Auxiliar" and permitidas:
        with st.container(border=True):
            st.markdown("**Reporte Diario consolidado de todas tus secciones**")
            if st.button("Generar Reporte Diario (todas mis secciones)", type="primary", use_container_width=True, key="rep_dl_todas_diario", icon=":material/summarize:"):
                hojas = _generar_hojas_diario(hoy_str(), permitidas)
                if not hojas: st.warning("Sin datos para hoy.", icon=":material/info:")
                else: st.download_button("Guardar PDF", generar_pdf_multilhoja(hojas, "Reporte Diario - " + hoy_str()), f"Reporte_diario_todas_{hoy_str()}.pdf", "application/pdf", use_container_width=True, key="rep_dl_todas_diario_pdf", icon=":material/picture_as_pdf:")
    gm = [{"grado": g, "n": len(secs)} for g in listar_grados() for secs in [[s for s in secciones_por_grado(g["id"]) if permitidas is None or s["id"] in permitidas]] if secs]
    if not gm: st.info("No hay secciones disponibles.", icon=":material/info:"); return
    if (sel_g := _botones_lista(gm, lambda it: f"{it['grado']['nombre']} ({it['n']})", lambda it: f"rep_g_{it['grado']['id']}", 3)):
        st.session_state["rep_grado_sel"] = sel_g["grado"]["id"]; st.rerun()
def _rep_sec_permitida(idsec, usuario):
    if not usuario: return False
    if usuario["rol"] in ("Admin", "Direccion"): return True
    if usuario["rol"] == "Auxiliar":
        return any(f["seccion_id"] == idsec for f in _cur_all("SELECT seccion_id FROM auxiliar_secciones WHERE usuario_id=?", (usuario["id"],)))
    return False
def _rep_pantalla_tipos(idsec):
    if not _rep_sec_permitida(idsec, st.session_state.get("user")):
        st.error("Sin permisos para esta sección.", icon=":material/lock:"); st.session_state.pop("rep_idsec", None); st.session_state.pop("rep_tipo", None); return
    sec = _get_sec(idsec)
    if not sec: st.warning("Sección no encontrada.", icon=":material/warning:"); st.session_state.pop("rep_idsec", None); st.rerun(); return
    if st.button("Regresar a secciones", key="rep_volver_secciones", icon=":material/arrow_back:"): st.session_state.pop("rep_idsec", None); st.session_state.pop("rep_tipo", None); st.rerun()
    st.subheader(f"{sec['grado']} {sec['seccion']} — Turno {sec['turno']}", icon=":material/groups:"); hoy = ahora().date()
    ult_lab = date(hoy.year, hoy.month, monthrange(hoy.year, hoy.month)[1])
    while ult_lab.weekday() >= 5: ult_lab -= timedelta(days=1)
    cierre_activo = hoy >= ult_lab; st.markdown("**Elige el tipo de reporte**"); c1, c2, c3 = st.columns(3)
    if c1.button("Reporte Diario", use_container_width=True, key="rep_tipo_btn_diario", icon=":material/today:"): st.session_state["rep_tipo"], st.session_state["rep_idsec_val"] = "diario", idsec; st.rerun()
    if cierre_activo:
        if c2.button("Cierre Mensual", use_container_width=True, key="rep_tipo_btn_mensual", icon=":material/calendar_month:"): st.session_state["rep_tipo"], st.session_state["rep_idsec_val"] = "mensual", idsec; st.rerun()
    else: c2.button("Cierre Mensual", use_container_width=True, disabled=True, key="rep_tipo_btn_mensual_disabled", help=f"Se activa a partir del {ult_lab}.", icon=":material/lock_clock:")
    if c3.button("Reporte General", use_container_width=True, key="rep_tipo_btn_general", icon=":material/analytics:"): st.session_state["rep_tipo"], st.session_state["rep_idsec_val"] = "general", idsec; st.rerun()
    if not cierre_activo: st.caption(f"El Cierre Mensual se activará el **{ult_lab}**.")
    if st.session_state.get("rep_tipo") and st.session_state.get("rep_idsec_val") == idsec:
        if st.button("Regresar a tipos", key="rep_volver_tipos", icon=":material/arrow_back:"): st.session_state.pop("rep_tipo", None); st.rerun()
        st.divider(); tipo = st.session_state["rep_tipo"]
        if tipo in ("diario", "mensual"): _rep_mostrar_reporte(idsec, tipo, hoy - timedelta(days=30), hoy)
        elif tipo == "general": _rep_general_por_turno_admin()
@st.fragment
def _rep_mostrar_reporte(idsec, tipo, desde, hasta):
    if not _rep_sec_permitida(idsec, st.session_state.get("user")):
        st.error("Sin permisos para esta sección.", icon=":material/lock:"); st.session_state.pop("rep_idsec_val", None); st.session_state.pop("rep_tipo", None); return
    _render_flash("_rep_aviso", banner=True)
    _control_faltas(); sec = _get_sec(idsec)
    if not sec: st.warning("Sección no encontrada.", icon=":material/warning:"); st.session_state.pop("rep_idsec_val", None); st.session_state.pop("rep_tipo", None); st.rerun(); return
    c_back, c_act = st.columns([3, 1])
    if c_back.button("Regresar a tipos de reporte", key="rep_volver_tipos_desde_mostrar", icon=":material/arrow_back:"): st.session_state.pop("rep_tipo", None); st.session_state.pop("rep_idsec_val", None); st.rerun()
    if c_act.button("Actualizar faltas", key="rep_forzar_faltas", icon=":material/refresh:", use_container_width=True):
        procesar_faltas_parciales(); st.session_state["_ultimo_control_faltas"] = time.time()
        _frag_ok_rerun(True, "Faltas actualizadas.", key="_rep_aviso")
    if tipo == "diario":
        st.subheader(f"Reporte Diario — {sec['grado']} {sec['seccion']}", icon=":material/today:")
        fs = st.date_input("Selecciona el día del reporte", value=ahora().date(), key="rep_fecha_sel").strftime("%Y-%m-%d")
        st.info(f"Corte en vivo hasta las **{ahora().strftime('%H:%M:%S')}**", icon=":material/schedule:"); hojas = _generar_hojas_diario(fs, [idsec])
        if not hojas: st.info(f"Sin datos para el día {fs}.", icon=":material/info:"); return
        _rep_dl_btns(hojas, f"Reporte_diario_{sec['grado']}_{sec['seccion']}_{fs}", "diario")
    elif tipo == "mensual":
        hoy = ahora().date(); st.subheader(f"Cierre Mensual — {sec['grado']} {sec['seccion']}", icon=":material/calendar_month:"); c1, c2 = st.columns(2)
        ms, ans = c1.selectbox("Mes", range(1, 13), index=hoy.month - 1, format_func=lambda x: MESES_ES[x], key="rep_mes_sel"), c2.number_input("Año", min_value=2020, max_value=2030, value=hoy.year, key="rep_ano_sel")
        hojas = _generar_hojas_mensual(ms, ans, [idsec])
        if not hojas: st.info("Sin datos para este mes.", icon=":material/info:"); return
        _rep_dl_btns(hojas, f"Cierre_mensual_{sec['grado']}_{sec['seccion']}_{MESES_ES[ms]}_{ans}", "mensual")
    elif tipo == "general": _rep_general_por_turno_admin_body()
def _rep_general_por_turno_admin_body():
    st.subheader("Reporte General por Auxiliar", icon=":material/analytics:"); st.caption("Muestra todas las secciones del turno."); turnos = listar_turnos()
    if not turnos: st.info("Sin turnos configurados.", icon=":material/info:"); return
    ops = {t["nombre"]: t["id"] for t in turnos}; sel_t = st.selectbox("Turno", list(ops.keys()), key="repgen_turno"); id_t = ops[sel_t]
    vc = next((v for v in listar_ventanas(id_t) if v["tipo"] == "clases"), None)
    if not vc: st.warning("Este turno no tiene ventana de clases configurada.", icon=":material/warning:"); return
    if hora_corta() < vc["hora_cierre"]: st.warning(f"La ventana de clases de **{sel_t}** aún está abierta (cierra a las {vc['hora_cierre']}).", icon=":material/schedule:"); return
    hoy_d = ahora().date(); c1, c2 = st.columns(2); desde, hasta = c1.date_input("Desde", hoy_d, key="repgen_desde"), c2.date_input("Hasta", hoy_d, key="repgen_hasta")
    if desde > hasta: st.error("La fecha Desde no puede ser mayor que Hasta.", icon=":material/error:"); return
    pid, dfp = None, listar_periodos()
    if not dfp.empty:
        ops_p = {f"{r['nombre']} ({r['fecha_inicio']} - {r['fecha_fin']})" + (" [CERRADO]" if r["cerrado"] else (" [ACTIVO]" if r["activo"] else "")): r["id"] for _, r in dfp.iterrows()}
        pid = ops_p[st.selectbox("Periodo", list(ops_p.keys()), key="repgen_pid")]
    cp = " AND ast.periodo_id = ?" if pid is not None else ""
    q = f"""SELECT s.id AS seccion_id,g.nombre AS grado,s.nombre AS seccion,COALESCE(u.nombres,'(Sin auxiliar)') AS auxiliar,
        COALESCE((SELECT COUNT(*) FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id WHERE a.seccion_id=s.id AND a.activo=1 AND ast.tipo='clases' AND ast.estado='Puntual' AND ast.fecha BETWEEN ? AND ? {cp}),0) AS puntuales,
        COALESCE((SELECT COUNT(*) FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id WHERE a.seccion_id=s.id AND a.activo=1 AND ast.tipo='clases' AND ast.estado='Falta' AND ast.fecha BETWEEN ? AND ? {cp}),0) AS faltas
        FROM secciones s JOIN grados g ON s.grado_id=g.id LEFT JOIN auxiliar_secciones ause ON ause.seccion_id=s.id LEFT JOIN usuarios u ON u.id=ause.usuario_id AND u.rol='Auxiliar' AND u.activo=1 WHERE s.turno_id=? ORDER BY g.nombre,s.nombre,u.nombres"""
    df = leer_df(q, [to_date(desde), to_date(hasta)] + ([pid] if pid is not None else []) + [to_date(desde), to_date(hasta)] + ([pid] if pid is not None else []) + [id_t])
    if df.empty: st.warning("No hay secciones creadas en este turno.", icon=":material/info:"); return
    df["total"] = df["puntuales"] + df["faltas"]; st.divider(); _kpis([("Secciones", len(df)), ("Puntuales", int(df["puntuales"].sum())), ("Faltas", int(df["faltas"].sum())), ("Total", int(df["total"].sum()))]); filas = []
    for aux in df["auxiliar"].unique().tolist():
        da = df[df["auxiliar"] == aux]
        for _, r in da.iterrows(): filas.append({"Auxiliar": aux, "Grado": r["grado"], "Seccion": r["seccion"], "Puntuales": int(r["puntuales"]), "Faltas": int(r["faltas"]), "Total": int(r["total"])})
        filas.append({"Auxiliar": f"  >> Subtotal {aux}", "Grado": "", "Seccion": "", "Puntuales": int(da["puntuales"].sum()), "Faltas": int(da["faltas"].sum()), "Total": int(da["total"].sum())})
    filas.append({"Auxiliar": "TOTAL GENERAL", "Grado": "", "Seccion": "", "Puntuales": int(df["puntuales"].sum()), "Faltas": int(df["faltas"].sum()), "Total": int(df["total"].sum())})
    df_exp = pd.DataFrame(filas); st.dataframe(df_exp, use_container_width=True, hide_index=True); c1, c2 = st.columns(2)
    c1.download_button("Descargar Excel", df_a_xlsx(df_exp, "General por auxiliar"), f"Reporte_general_{sel_t}_{desde}_{hasta}.xlsx", use_container_width=True, key="repgen_dl_x", icon=":material/table_view:")
    c2.download_button("Descargar PDF", generar_pdf_tabla_ancha(df_exp, f"Reporte general {sel_t}", f"{desde} a {hasta}"), f"Reporte_general_{sel_t}_{desde}_{hasta}.pdf", "application/pdf", use_container_width=True, key="repgen_dl_p", type="primary", icon=":material/picture_as_pdf:")
@st.fragment
def _rep_general_por_turno_admin():
    _rep_general_por_turno_admin_body()
def vista_reportes():
    if not (usuario := _req_rol("Admin", "Direccion", "Auxiliar")): return
    _hud("Reportes y Consultas", "Exportación oficial PDF y Excel por sección o turno", icon="assessment", badge="REPORTES")
    rol = usuario["rol"]
    if not st.session_state.get("_rep_iniciado"):
        for k in ["rep_grado_sel", "rep_idsec", "rep_tipo", "rep_idsec_val", "rep_desde_val", "rep_hasta_val", "rep_modo_admin"]: st.session_state.pop(k, None)
        st.session_state["_rep_iniciado"] = True
    if rol == "Admin":
        modo = st.radio("Modo", ["Por sección", "Reporte general por auxiliar"], key="rep_modo_admin", horizontal=True, label_visibility="collapsed")
        if modo == "Reporte general por auxiliar":
            if st.button("Volver a reportes por sección", key="rep_volver_modo", icon=":material/arrow_back:"): st.session_state.pop("rep_modo_admin", None); st.session_state["_rep_iniciado"] = False; st.rerun()
            _rep_general_por_turno_admin(); return
    if st.session_state.get("rep_tipo") and st.session_state.get("rep_idsec_val"): _rep_mostrar_reporte(st.session_state.get("rep_idsec_val"), st.session_state.get("rep_tipo"), ahora().date() - timedelta(days=30), ahora().date()); return
    if st.session_state.get("rep_idsec"): _rep_pantalla_tipos(st.session_state["rep_idsec"]); return
    _rep_seleccionar_seccion(usuario)
@st.fragment
def _frag_crear_alumno():
    _render_flash("_al_crear_aviso", banner=True)
    st.subheader("Crear alumno manualmente", icon=":material/person_add:"); grados = listar_grados()
    if not grados: st.warning("No hay grados.", icon=":material/warning:"); return
    with st.container(border=True):
        c1, c2 = st.columns(2); dni, nom, pat = c1.text_input("DNI * (8 dígitos)", max_chars=8, key="nue_al_dni"), c1.text_input("Nombres *", key="nue_al_nom"), c1.text_input("Apellido Paterno *", key="nue_al_pat")
        mat, g = c2.text_input("Apellido Materno", key="nue_al_mat"), c2.selectbox("Grado *", grados, format_func=lambda x: x["nombre"], key="nue_al_grado")
        secs = secciones_por_grado(g["id"]) if g else []; s = c2.selectbox("Sección *", secs, format_func=lambda x: x["nombre"], key=f"nue_al_sec_{g['id'] if g else 0}") if secs else None
        c3, c4 = st.columns(2); apo, tel = c3.text_input("Apoderado (opcional)", key="nue_al_apo"), c4.text_input("Teléfono (opcional)", key="nue_al_tel")
        if confirmar_accion("nue_al", "Crear alumno", "¿Estás seguro de crear este alumno?", icon=":material/person_add:"):
            if not dni or not nom or not pat or not s: st.error("Completa obligatorios.", icon=":material/error:")
            elif not re.fullmatch(r"\d{8}", dni.strip()): st.error("DNI inválido (8 dígitos).", icon=":material/error:")
            else:
                ok, msg = crear_alumno(dni.strip(), nom.strip(), pat.strip(), mat.strip(), s["id"], apo.strip(), tel.strip(), st.session_state["user"])
                if ok:
                    for k in ["nue_al_dni", "nue_al_nom", "nue_al_pat", "nue_al_mat", "nue_al_apo", "nue_al_tel"]: st.session_state.pop(k, None)
                _frag_ok_rerun(ok, msg, key="_al_crear_aviso")
@st.fragment
def _frag_editar_alumno():
    _render_flash("_al_ed_aviso", banner=True)
    st.subheader("Editar alumno", icon=":material/edit:"); idg, ids, texto = filtros_grado_seccion_nombre("ed_al")
    if not (texto or idg): st.info("Selecciona un grado o busca por nombre/DNI para empezar.", icon=":material/info:"); return
    df = buscar_alumnos(texto, idg, ids, limite=50)
    if df.empty: st.info("Sin coincidencias.", icon=":material/search_off:"); return
    ops = {f"{r['nombre_completo']} - {r['grado']} {r['seccion']}": r["id"] for _, r in df.iterrows()}; idal = ops[st.selectbox("Alumno", list(ops.keys()), key="ed_sel")]
    datos = _cur_one("SELECT a.*,g.id AS grado_id,g.nombre AS grado,s.id AS seccion_id,s.nombre AS seccion FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE a.id=?", (idal,))
    if not datos: st.error("Alumno no encontrado.", icon=":material/error:"); return
    st.info(f"**{datos['nombres']} {datos['apellido_paterno']}** — DNI: {datos['dni']} — Actualmente en **{datos['grado']} {datos['seccion']}**", icon=":material/badge:")
    with st.container(border=True):
        c1, c2 = st.columns(2); apo, tel = c1.text_input("Apoderado", value=datos["nombre_apoderado"] or "", key=f"ed_apo_{idal}"), c1.text_input("Teléfono", value=datos["telefono_apoderado"] or "", key=f"ed_tel_{idal}")
        grados = listar_grados(); g = c2.selectbox("Grado *", grados, index=next((i for i, x in enumerate(grados) if x["id"] == datos["grado_id"]), 0), format_func=lambda x: x["nombre"], key=f"ed_grado_{idal}")
        secs, conteo = (secciones_por_grado(g["id"]) if g else []), _conteo_alumnos_secciones()
        s = c2.selectbox("Sección *", secs, index=next((i for i, x in enumerate(secs) if x["id"] == datos["seccion_id"]), 0), format_func=lambda x: f"{x['nombre']} ({conteo.get(x['id'], 0)} alumnos)", key=f"ed_seccion_{idal}_{g['id'] if g else 0}")
        if (g and g["id"] != datos["grado_id"]) or (s and s["id"] != datos["seccion_id"]): st.warning(f"Mover de **{datos['grado']} {datos['seccion']}** -> **{g['nombre']} {s['nombre'] if s else '?'}**", icon=":material/swap_horiz:")
        if confirmar_accion(f"ed_al_{idal}", "Guardar cambios", "¿Estás seguro de guardar estos cambios?", icon=":material/save:"):
            if not g or not s: st.error("Selecciona grado y sección.", icon=":material/error:")
            else: _frag_ok_rerun(*editar_alumno(idal, apo, tel, s["id"], datos["dni"], st.session_state["user"]), key="_al_ed_aviso")
@st.fragment
def _frag_listar_alumnos():
    idg, ids, texto = filtros_grado_seccion_nombre("list_al")
    if st.button("Buscar Alumnos", type="primary", use_container_width=True, icon=":material/search:"): st.session_state["_realizar_busqueda_alumnos"] = True
    if st.session_state.get("_realizar_busqueda_alumnos"):
        if not idg and not ids and not texto: st.info("Selecciona un grado, una sección o escribe un nombre para buscar.", icon=":material/info:"); return
        df = buscar_alumnos(texto, idg, ids, limite=500); st.caption(f"**{len(df)} alumnos encontrados**")
        if df.empty: st.info("Sin resultados para esta búsqueda.", icon=":material/search_off:"); return
        df_m = df[['nombre_completo', 'grado', 'seccion', 'turno', 'dni']].copy(); df_m.columns = ["Apellidos y Nombres", "Grado", "Sección", "Turno", "DNI"]
        st.dataframe(df_m, use_container_width=True, hide_index=True); st.divider(); st.subheader("Ver perfil de un alumno", icon=":material/account_circle:")
        ops = {f"{r['nombre_completo']} - {r['grado']} {r['seccion']}": r["id"] for _, r in df.iterrows()}; sel = st.selectbox("Selecciona el alumno", list(ops.keys()), key="perfil_sel_lista")
        if st.button("Ver perfil completo", use_container_width=True, type="primary", icon=":material/open_in_new:"): st.session_state["perfil_alumno_id"], st.session_state["_realizar_busqueda_alumnos"] = ops[sel], False; st.rerun()
def vista_alumnos():
    if not _req_rol("Admin", "Direccion"): return
    if (pid := st.session_state.get("perfil_alumno_id")): _perfil_alumno(pid); return
    _hud("Directorio de Alumnos", "Consulta, alta manual y edición de matrícula", icon="school", badge="MATRÍCULA")
    t1, t2, t3 = st.tabs([":material/list: Listar", ":material/person_add: Crear", ":material/edit: Editar"])
    with t1: _frag_listar_alumnos()
    with t2: _frag_crear_alumno()
    with t3: _frag_editar_alumno()
def _contenido_grados_secciones():
    df = leer_df("SELECT g.nombre AS Grado,s.nombre AS Seccion,t.nombre AS Turno,(SELECT COUNT(*) FROM alumnos a WHERE a.seccion_id=s.id AND a.activo=1) AS Alumnos FROM secciones s JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id ORDER BY t.nombre,g.nombre,s.nombre")
    if df.empty: st.info("No hay secciones creadas todavía.", icon=":material/info:"); return
    _kpis([("Total Secciones", len(df)), ("Total Matriculados", int(df["Alumnos"].sum())), ("Grados Activos", int(df["Grado"].nunique()))])
    with st.container(border=True):
        st.subheader("Distribución por Grado y Turno", icon=":material/bar_chart:")
        st.plotly_chart(px.bar(df, x="Alumnos", y="Grado", color="Turno", orientation='h', barmode='group', color_discrete_sequence=["#E87B4A", "#2E86C1"]), use_container_width=True)
    st.subheader("Detalle por Grado", icon=":material/table_chart:"); grados_disp = df["Grado"].unique().tolist(); tabs = st.tabs(grados_disp)
    for i, grado in enumerate(grados_disp):
        with tabs[i]:
            df_g = df[df["Grado"] == grado]
            for turno in ["Mañana", "Tarde"]:
                df_t = df_g[df_g["Turno"] == turno]
                if df_t.empty: continue
                st.markdown(f"**Turno {turno}**"); df_m = df_t[["Seccion", "Alumnos"]].copy(); df_m.columns = ["Sección", "Cantidad de Alumnos"]
                st.dataframe(df_m.sort_values("Sección"), use_container_width=True, hide_index=True)
def vista_grados_secciones():
    if not _req_rol("Admin"): return
    _hud("Grados y Secciones", "Distribución de matrícula activa por grado y turno", icon="grid_view", badge="ESTRUCTURA")
    _contenido_grados_secciones()
def vista_carnets():
    if not _req_rol("Admin", "Direccion"): return
    _hud("Generador de Carnets QR", "Emisión individual, por aula o selección personalizada", icon="badge", badge="FOTOCONTRATO")
    if st.session_state.get("carn_ver_seccion"): _carnets_ver_seccion(st.session_state["carn_ver_seccion"]); return
    grados = listar_grados()
    if not grados: st.warning("No hay grados registrados.", icon=":material/warning:"); return
    with st.container(border=True):
        st.subheader("Descargar por sección", icon=":material/print:")
        og = {g["nombre"]: g["id"] for g in grados}; g_sel = st.selectbox("Selecciona el grado", list(og.keys()), key="carn_grado_selbox"); secs = secciones_por_grado(og[g_sel])
        if not secs: st.info(f"El grado {g_sel} no tiene secciones creadas.", icon=":material/info:"); return
        cnt = _conteo_alumnos_secciones(); os_map = {f"{s['nombre']} ({cnt.get(s['id'], 0)} alumnos)": s["id"] for s in secs}
        s_sel = st.selectbox("Selecciona la sección", list(os_map.keys()), key="carn_sec_selbox")
        if st.button("Entrar a la sección", type="primary", use_container_width=True, icon=":material/arrow_forward:"): st.session_state["carn_ver_seccion"] = os_map[s_sel]; st.rerun()
@st.fragment
def _carnets_ver_seccion(idsec):
    sec = _get_sec(idsec)
    if not sec: st.warning("Sección no encontrada.", icon=":material/warning:"); st.session_state.pop("carn_ver_seccion", None); return
    if st.button("Regresar a grados", key="carn_volver", icon=":material/arrow_back:"): st.session_state.pop("carn_ver_seccion", None); st.rerun()
    st.subheader(f"{sec['grado']} {sec['seccion']} — Turno {sec['turno']}", icon=":material/groups:")
    _render_flash("_carn_aviso", banner=True)
    df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos.", icon=":material/info:"); return
    if "canasta_carnets" not in st.session_state: st.session_state["canasta_carnets"] = []
    with st.container(border=True):
        st.markdown("**1. Carnet Individual**")
        c1, c2 = st.columns([3, 1]); ops_a = {al["nombre_completo"]: al["id"] for _, al in df.iterrows()}
        al_sel = c1.selectbox("Alumno", list(ops_a.keys()), label_visibility="collapsed"); dni_sel = df[df["id"] == ops_a[al_sel]]["dni"].values[0]; pdf_ind = pdf_carnet_individual(dni_sel)
        if pdf_ind: c2.download_button("Descargar Carnet", pdf_ind, f"carnet_{dni_sel}.pdf", "application/pdf", use_container_width=True, icon=":material/download:")
    with st.container(border=True):
        st.markdown("**2. PDF del Salón Completo**")
        if st.button("Generar PDF del Salón Completo", type="primary", use_container_width=True, icon=":material/print:"):
            with st.spinner("Generando PDF..."): pdf = pdf_carnets_por_seccion(idsec)
            if pdf: st.download_button("Guardar PDF del Salón", pdf, f"carnets_{sec['grado']}{sec['seccion']}.pdf", "application/pdf", use_container_width=True, key="dl_salon", icon=":material/download:")
    with st.container(border=True):
        st.markdown("**3. PDF de Seleccionados (Cualquier Salón)**")
        busq = st.text_input("Buscar alumno por nombre o DNI", key="buscar_al_global", placeholder="Ej: Juan o 74105299")
        if busq:
            df_g = buscar_alumnos(texto=busq, limite=10)
            if df_g.empty: st.info("No se encontraron alumnos.", icon=":material/search_off:")
            else:
                og = {f"{r['nombre_completo']} - {r['grado']} {r['seccion']}": r["id"] for _, r in df_g.iterrows()}; ag_sel = st.selectbox("Selecciona alumno", list(og.keys()), key="global_al_sel")
                if st.button("Agregar a la Lista", use_container_width=True, icon=":material/add_circle:"):
                    ida = og[ag_sel]
                    if ida not in st.session_state["canasta_carnets"]: st.session_state["canasta_carnets"].append(ida); _frag_ok_rerun(True, f"{ag_sel} agregado.", key="_carn_aviso")
                    else: st.warning("Ya está en la lista.", icon=":material/warning:")
        if (canasta := st.session_state["canasta_carnets"]):
            st.info(f"**{len(canasta)}** alumno(s) en la lista.", icon=":material/checklist:")
            detalles = [dict(r) for r in _cur_all(f"SELECT a.id,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS nombre,g.nombre AS grado,s.nombre AS seccion FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE a.id IN ({','.join('?'*len(canasta))})", canasta)]
            for d in detalles:
                c1, c2 = st.columns([4, 1]); c1.write(f"{d['nombre']} ({d['grado']} {d['seccion']})")
                if c2.button("Quitar", key=f"rm_canasta_{d['id']}", icon=":material/delete:", use_container_width=True): st.session_state["canasta_carnets"].remove(d["id"]); st.rerun(scope="fragment")
            c1, c2 = st.columns(2)
            if c1.button("Vaciar Lista", use_container_width=True, icon=":material/delete_sweep:"): st.session_state["canasta_carnets"] = []; st.rerun(scope="fragment")
            if c2.button("Generar PDF de la Lista", type="primary", use_container_width=True, icon=":material/picture_as_pdf:"):
                with st.spinner("Generando PDF..."): pdf = pdf_carnets_seleccionados(canasta, titulo="Carnets Seleccionados")
                if pdf: st.download_button("Guardar PDF Seleccionados", pdf, "carnets_seleccionados.pdf", "application/pdf", use_container_width=True, key="dl_canasta", icon=":material/download:")
@st.fragment
def _frag_ventanas_editor():
    _render_flash("_vent_aviso", banner=True)
    opts_h = [f"{h:02d}:{m:02d}" for h in range(24) for m in range(0, 60, 5)]
    def _snap(hs):
        if hs in opts_h: return hs
        h, m = map(int, hs.split(":")); m = round(m / 5) * 5; m, h = (0, (h + 1) % 24) if m >= 60 else (m, h); return f"{h:02d}:{m:02d}"
    for turno in listar_turnos():
        st.subheader("Turno " + turno["nombre"], icon=":material/wb_twilight:"); vt = listar_ventanas(turno["id"])
        for v in vt:
            with st.expander(f"{v['nombre']} ({v['tipo']}) — {v['hora_apertura']} a {v['hora_cierre']}", expanded=True, icon=":material/tune:"):
                c1, c2, c3 = st.columns(3)
                ap = c1.select_slider("Apertura", options=opts_h, value=_snap(v["hora_apertura"]), key=f"ap_{v['id']}")
                lim = c2.select_slider("Límite Puntual", options=opts_h, value=_snap(v["hora_limite_puntual"] or v["hora_apertura"]), key=f"lim_{v['id']}")
                ci = c3.select_slider("Cierre", options=opts_h, value=_snap(v["hora_cierre"]), key=f"ci_{v['id']}")
                _kpis([("Apertura", ap), ("Límite Puntual", lim), ("Cierre", ci)])
                choque = next((ov for ov in vt if ov["id"] != v["id"] and ap < ov["hora_cierre"] and ci > ov["hora_apertura"]), None)
                if choque: st.warning(f"Este horario se cruza con **{choque['nombre']}** ({choque['hora_apertura']} - {choque['hora_cierre']}).", icon=":material/warning:")
                if confirmar_accion(f"vent_{v['id']}", "Guardar cambios", "¿Guardar este horario?", icon=":material/save:"):
                    if lim > ci: st.error("El límite puntual no puede ser mayor al cierre.", icon=":material/error:")
                    elif ap > lim: st.error("La apertura no puede ser mayor al límite.", icon=":material/error:")
                    elif choque: st.error("Hay un choque de horario. Ajusta las barras.", icon=":material/error:")
                    else:
                        escribir("UPDATE ventanas SET hora_apertura=?,hora_limite_puntual=?,hora_cierre=? WHERE id=?", (ap, lim, ci, v["id"]))
                        _clear_caches(); auditar(st.session_state["user"]["usuario"], f"Edito ventana id={v['id']}")
                        _frag_ok_rerun(True, "Ventana actualizada.", key="_vent_aviso")
def vista_ventanas():
    if not (usuario := _req_rol("Admin", "Direccion")): return
    if usuario["rol"] == "Admin":
        _hud("Ventanas, Días Especiales y Grados", "Calibración horaria, calendario institucional y estructura de secciones", icon="schedule", badge="CONFIGURACIÓN")
        t_hor, t_dias, t_grad = st.tabs([":material/schedule: Horarios", ":material/event: Días especiales", ":material/grid_view: Grados y Secciones"])
        with t_hor: _frag_ventanas_editor()
        with t_dias: _contenido_dias_especiales(usuario)
        with t_grad: _contenido_grados_secciones()
    else:
        _hud("Días Especiales y Feriados", "Calendario de eventos institucionales y días no laborables", icon="event", badge="CALENDARIO")
        _contenido_dias_especiales(usuario)
def puede_gestionar_usuario(usuario_actual, id_objetivo):
    if not _es_rol(usuario_actual, "Admin"): return False, "Sin permisos."
    obj = _cur_one("SELECT id,rol,es_principal,usuario FROM usuarios WHERE id=?", (id_objetivo,))
    if not obj: return False, "Usuario no encontrado."
    if id_objetivo == usuario_actual["id"]: return False, "Para cambiar tus datos usa Mi cuenta."
    if (usuario_actual.get("es_principal") or 0) == 1: return True, ""
    return (False, "No tienes permisos para gestionar a un Admin.") if obj["rol"] == "Admin" else (True, "")
def _usuario_form_editar(idu):
    if not (usuario := _req_rol("Admin")): return
    ok_g, msg_g = puede_gestionar_usuario(usuario, idu)
    if not ok_g: st.error(msg_g, icon=":material/lock:"); return
    sp, datos = (usuario.get("es_principal") or 0) == 1, _cur_one("SELECT * FROM usuarios WHERE id=?", (idu,))
    if not datos: st.error("Usuario no encontrado.", icon=":material/error:"); return
    with st.container(border=True):
        c1, c2 = st.columns(2); u, n = c1.text_input("Usuario", value=datos["usuario"], key=f"eu_u_{idu}"), c1.text_input("Nombres", value=datos["nombres"], key=f"eu_n_{idu}")
        p, roles_e = c2.text_input("Nueva contraseña (opcional)", type="password", key=f"eu_p_{idu}"), (["Admin", "Direccion", "Auxiliar"] if sp else ["Direccion", "Auxiliar"])
        r, act = c2.selectbox("Rol", roles_e, index=(roles_e.index(datos["rol"]) if datos["rol"] in roles_e else 0), key=f"eu_r_{idu}"), c2.checkbox("Activo", value=bool(datos["activo"]), key=f"eu_a_{idu}")
        if confirmar_accion(f"eu_{idu}", "Guardar cambios", "¿Guardar los cambios de este usuario?", icon=":material/save:"):
            u_norm = u.strip().lower()
            if not re.fullmatch(r"[a-z0-9._-]{3,32}", u_norm): st.error("Usuario inválido (3-32 chars: a-z, 0-9, . _ -).", icon=":material/error:")
            elif not n.strip(): st.error("Nombres obligatorios.", icon=":material/error:")
            elif p and len(p) < 6: st.error("La nueva contraseña debe tener mínimo 6 caracteres.", icon=":material/error:")
            else:
                with cursor() as (con, cur):
                    cur.execute("SELECT id FROM usuarios WHERE LOWER(usuario)=? AND id!=?", (u_norm, idu))
                    if cur.fetchone(): st.error("Ya existe otro usuario con ese nombre.", icon=":material/error:")
                    else:
                        if p: cur.execute("UPDATE usuarios SET usuario=?,nombres=?,rol=?,password=?,debe_cambiar_password=0,activo=? WHERE id=?", (u_norm, n.strip(), r, hashear_password(p), 1 if act else 0, idu))
                        else: cur.execute("UPDATE usuarios SET usuario=?,nombres=?,rol=?,activo=? WHERE id=?", (u_norm, n.strip(), r, 1 if act else 0, idu))
                        if p or not act or r != datos["rol"] or u_norm != datos["usuario"]: _revocar_sesiones_usuario(idu)
                        _clear_caches(); auditar(usuario["usuario"], "Edito usuario " + u_norm); st.session_state.pop(f"_editando_u_{idu}", None); st.session_state.pop("_usuario_editando_activo", None); _frag_ok_rerun(True, "Usuario editado.", key="_aviso_usr_list")
@st.fragment
def _frag_usuarios_botones():
    if not (usuario := _req_rol("Admin")): return
    _render_flash("_aviso_usr_list", banner=True)
    sp = (usuario.get("es_principal") or 0) == 1
    st.subheader("Buscar Usuarios", icon=":material/manage_accounts:"); c1, c2 = st.columns(2)
    f_rol, f_nom = c1.selectbox("Filtrar por Rol", ["Todos", "Admin", "Direccion", "Auxiliar"], key="usr_filtro_rol"), c2.text_input("Buscar por nombre o usuario", key="usr_filtro_nombre", placeholder="Ej: admin")
    if st.button("Buscar Usuarios", type="primary", use_container_width=True, icon=":material/search:"): st.session_state["_buscar_usuarios_activado"] = True
    if st.session_state.get("_buscar_usuarios_activado"):
        if f_rol == "Todos" and not f_nom.strip(): st.info("Selecciona un rol o escribe un nombre para buscar.", icon=":material/info:"); return
        q, params = "SELECT id,usuario,rol,nombres,activo,ultimo_login,es_principal FROM usuarios WHERE 1=1", []
        if not sp: q += " AND (id=? OR rol!='Admin')"; params.append(usuario["id"])
        if f_rol != "Todos": q += " AND rol=?"; params.append(f_rol)
        if f_nom.strip(): q += " AND (LOWER(nombres) LIKE ? OR LOWER(usuario) LIKE ?)"; pat = f"%{f_nom.strip().lower()}%"; params += [pat, pat]
        df = leer_df(q + " ORDER BY nombres,usuario", params)
        if df.empty: st.info("No se encontraron usuarios con esos filtros.", icon=":material/search_off:"); return
        st.caption(f"**{len(df)} usuarios encontrados**"); df_m = df.copy(); df_m["estado"] = df_m["activo"].apply(lambda x: "Activo" if x else "Inactivo")
        df_m["rol_ui"] = df_m.apply(lambda r: "Admin (principal)" if (r["rol"] == "Admin" and r["es_principal"]) else ("Sub Admin" if r["rol"] == "Admin" else r["rol"]), axis=1)
        df_m = df_m[["nombres", "usuario", "rol_ui", "estado", "ultimo_login"]]; df_m.columns = ["Nombres", "Usuario", "Rol", "Estado", "Último Login"]
        st.dataframe(df_m, use_container_width=True, hide_index=True); st.divider(); st.subheader("Editar un usuario", icon=":material/edit:")
        ops = {f"{r['nombres']} ({r['usuario']})": r["id"] for _, r in df.iterrows()}; sel = st.selectbox("Selecciona el usuario", list(ops.keys()))
        if st.button("Ver / Editar usuario seleccionado", use_container_width=True, icon=":material/edit_note:"): st.session_state["_usuario_editando_activo"] = ops[sel]; st.rerun(scope="fragment")
    if (ue := st.session_state.get("_usuario_editando_activo")):
        st.divider(); ok, msg = puede_gestionar_usuario(usuario, ue)
        if not ok: st.warning(msg, icon=":material/warning:"); st.session_state.pop("_usuario_editando_activo", None)
        else: _usuario_form_editar(ue)
        if st.button("Cancelar edición", key="cancel_edit_activo", icon=":material/close:"): st.session_state.pop("_usuario_editando_activo", None); st.rerun(scope="fragment")
@st.fragment
def _frag_usuarios_crear():
    if not (usuario := _req_rol("Admin")): return
    sp = (usuario.get("es_principal") or 0) == 1; st.subheader("Crear usuario", icon=":material/person_add:")
    _render_flash("_aviso_usr_crear", banner=True)
    with st.container(border=True):
        c1, c2 = st.columns(2); u, p = c1.text_input("Usuario", key="crear_u_usuario"), c1.text_input("Contraseña", type="password", key="crear_u_pass")
        n, r = c2.text_input("Nombres", key="crear_u_nombres"), c2.selectbox("Rol", ["Admin", "Direccion", "Auxiliar"] if sp else ["Direccion", "Auxiliar"], key="crear_u_rol"); idt = None
        if r == "Auxiliar": t_lbl = st.selectbox("Turno", [x["nombre"] for x in listar_turnos()], key="crear_u_turno"); idt = next((x["id"] for x in listar_turnos() if x["nombre"] == t_lbl), None)
        if confirmar_accion("crear_u", "Crear usuario", "¿Estás seguro de crear este usuario?", icon=":material/person_add:"):
            un = u.strip().lower()
            if not un or not p or not n.strip(): st.error("Completa usuario, contraseña y nombres.", icon=":material/error:")
            elif not re.fullmatch(r"[a-z0-9._-]{3,32}", un): st.error("Usuario inválido (3-32 chars: a-z, 0-9, . _ -).", icon=":material/error:")
            elif len(p) < 6: st.error("Mínimo 6 caracteres.", icon=":material/error:")
            elif r == "Auxiliar" and not idt: st.error("Selecciona un turno.", icon=":material/error:")
            else:
                with cursor() as (con, cur):
                    cur.execute("SELECT 1 FROM usuarios WHERE LOWER(usuario)=?", (un,))
                    if cur.fetchone(): st.error("El usuario ya existe.", icon=":material/error:")
                    else:
                        try:
                            cur.execute("INSERT INTO usuarios(usuario,password,rol,nombres,turno_asignado,es_principal) VALUES(?,?,?,?,?,0)", (un, hashear_password(p), r, n.strip(), idt))
                            _clear_caches(); auditar(usuario["usuario"], "Creo usuario " + un); _backup_r2(f"tras crear usuario {un}", True)
                            for k in ["crear_u_usuario", "crear_u_pass", "crear_u_nombres", "crear_u_rol", "crear_u_turno"]: st.session_state.pop(k, None)
                            _frag_ok_rerun(True, "Usuario creado y en respaldo hacia R2.", key="_aviso_usr_crear")
                        except Exception as e: st.error("Ese usuario ya existe." if "unique" in str(e).lower() else f"Error: {e}", icon=":material/error:")
@st.fragment
def _frag_usuarios_asignar():
    if not (usuario := _req_rol("Admin")): return
    _render_flash("_aviso_usr_asig", banner=True)
    st.subheader("Asignar secciones a Auxiliares", icon=":material/assignment_ind:"); st.caption("Cada sección solo puede estar asignada a un auxiliar.")
    dfa = leer_df("SELECT id,usuario,nombres,turno_asignado FROM usuarios WHERE rol='Auxiliar' AND activo=1 ORDER BY nombres")
    if dfa.empty: st.info("Sin auxiliares.", icon=":material/info:"); return
    ops = {f"{r['nombres']} ({r['usuario']})": r["id"] for _, r in dfa.iterrows()}; ida = ops[st.selectbox("Auxiliar", list(ops.keys()), key="asig_aux_sel")]
    ta = _cur_one("SELECT turno_asignado FROM usuarios WHERE id=?", (ida,))
    if not (ta and ta["turno_asignado"]): st.warning("Este auxiliar no tiene turno asignado.", icon=":material/warning:"); return
    secs = sorted(secciones_por_turno(ta["turno_asignado"]), key=lambda s: (s["grado"], s["nombre"]))
    otros = {r["seccion_id"] for r in _cur_all("SELECT seccion_id FROM auxiliar_secciones WHERE usuario_id!=?", (ida,))}
    asig = {r["seccion_id"] for r in _cur_all("SELECT seccion_id FROM auxiliar_secciones WHERE usuario_id=?", (ida,))}
    disp = [s for s in secs if s["id"] not in otros]
    with st.form(f"form_asig_{ida}"):
        st.write("Secciones disponibles:")
        cols = st.columns(3)
        sel_s = [s["id"] for idx, s in enumerate(disp) if cols[idx % 3].checkbox(f"{s['grado']} {s['nombre']}", value=s["id"] in asig, key=f"asig_{ida}_{s['id']}")]
        guardar = st.form_submit_button("Guardar asignaciones", type="primary", icon=":material/save:", use_container_width=True)
    if guardar:
        with cursor() as (con, cur):
            cur.execute("DELETE FROM auxiliar_secciones WHERE usuario_id=?", (ida,))
            for sid in sel_s:
                try: cur.execute("INSERT INTO auxiliar_secciones(usuario_id,seccion_id) VALUES(?,?)", (ida, sid))
                except Exception as e:
                    if "unique" in str(e).lower(): st.warning("La sección ya estaba asignada.", icon=":material/warning:")
        auditar(usuario["usuario"], f"Asigno {len(sel_s)} secciones a usuario_id={ida}"); _backup_r2("tras asignar secciones", True)
        _frag_ok_rerun(True, "Asignaciones guardadas.", key="_aviso_usr_asig")
@st.fragment
def _frag_usuarios_mantenimiento():
    if not (usuario := _req_rol("Admin")): return
    _render_flash("_aviso_usr_mant", banner=True)
    st.subheader("Modo mantenimiento", icon=":material/engineering:")
    if modo_mantenimiento():
        st.error("El sistema está en MANTENIMIENTO.", icon=":material/warning:")
        if confirmar_accion("mant_off", "Desactivar mantenimiento", "¿Desactivar mantenimiento?", icon=":material/power_settings_new:"):
            desactivar_mantenimiento(usuario); _frag_ok_rerun(True, "Mantenimiento desactivado.", key="_aviso_usr_mant")
    else:
        st.success("El sistema está operativo.", icon=":material/check_circle:"); msg = st.text_input("Mensaje para mostrar (opcional)", key="mant_msg")
        if confirmar_accion("mant_on", "Activar mantenimiento", "¿Activar mantenimiento?", icon=":material/engineering:"):
            activar_mantenimiento(usuario, msg); _frag_ok_rerun(True, "Mantenimiento activado.", key="_aviso_usr_mant")
def _contenido_usuarios(usuario):
    t1, t2, t3, t4 = st.tabs([":material/group: Usuarios", ":material/person_add: Crear", ":material/assignment_ind: Asignar secciones", ":material/engineering: Mantenimiento"])
    with t1: _frag_usuarios_botones()
    with t2: _frag_usuarios_crear()
    with t3: _frag_usuarios_asignar()
    with t4: _frag_usuarios_mantenimiento()
def vista_usuarios():
    if not (usuario := _req_rol("Admin")): return
    _hud("Gestión de Usuarios y Accesos", "Cuentas del personal, asignación de aulas y modo servicio", icon="admin_panel_settings", badge="SEGURIDAD")
    _contenido_usuarios(usuario)
def _frag_importar_excel():
    st.subheader("Cargar alumnos al periodo", icon=":material/upload_file:"); st.info("Columnas: DNI, Nombres, Apellido Paterno, Apellido Materno, Grado, Sección, Turno, Apoderado, Teléfono.", icon=":material/info:"); st.caption("Si un DNI ya existe, se reactiva y actualiza.")
    arch = st.file_uploader("Sube el Excel", type=["xlsx", "xls"], key="import_excel_periodo")
    if not arch: return
    df = pd.read_excel(arch); st.caption(f"**{len(df)}** filas detectadas."); cols = list(df.columns)
    with st.form("mapeo_periodo"):
        c1, c2 = st.columns(2)
        m_dni, m_nom, m_pat, m_mat = c1.selectbox("DNI *", cols), c1.selectbox("Nombres *", cols), c1.selectbox("Apellido Paterno *", cols), c1.selectbox("Apellido Materno", [""] + cols)
        m_gra, m_sec, m_tur, m_an, m_at = c2.selectbox("Grado *", cols), c2.selectbox("Sección *", cols), c2.selectbox("Turno *", cols), c2.selectbox("Nombre Apoderado", [""] + cols), c2.selectbox("Teléfono Apoderado", [""] + cols)
        validar = st.form_submit_button("Validar archivo", type="primary", icon=":material/fact_check:", use_container_width=True)
    if validar:
        val, errs, res = validar_importacion(df, {"dni": m_dni, "nombres": m_nom, "apellido_paterno": m_pat, "apellido_materno": m_mat, "grado": m_gra, "seccion": m_sec, "turno": m_tur, "apoderado_nombre": m_an, "apoderado_telefono": m_at})
        st.session_state["_iv"], st.session_state["_ie"], st.session_state["_ir"] = val, errs, res
    if "_ir" in st.session_state:
        r = st.session_state["_ir"]; _kpis([("Total", r["total"]), ("Válidas", r["validas"]), ("Errores", r["errores"])])
        if st.session_state.get("_ie"):
            with st.expander("Detalle de errores", icon=":material/error:"): st.dataframe(pd.DataFrame(st.session_state["_ie"]), use_container_width=True)
        if st.session_state.get("_iv") and confirmar_accion("importar_excel", "Importar válidas", "¿Importar los alumnos válidos?", icon=":material/publish:"):
            with st.spinner("Insertando alumnos..."): ins, reac, errs = insertar_alumnos_validos(st.session_state["_iv"]); _backup_r2("tras importar excel", True)
            st.toast(f"{ins} importados, {reac} reactivados.", icon=":material/check_circle:")
            if errs: st.warning(f"{len(errs)} errores al insertar", icon=":material/warning:")
            for k in ["_iv", "_ie", "_ir"]: st.session_state.pop(k, None)
            _flash(f"{ins} importados, {reac} reactivados.", "success", ":material/check_circle:"); st.rerun()
@st.fragment
def _frag_auditoria_logs():
    df = obtener_auditoria(500); st.caption(f"Últimos **{len(df)}** eventos registrados")
    if not df.empty: st.dataframe(df, use_container_width=True, hide_index=True)
    else: st.info("Sin registros de auditoría.", icon=":material/info:")
@st.fragment
def _frag_auditoria_periodos(usuario):
    st.subheader("Crear nuevo periodo", icon=":material/add_box:")
    with st.form("crear_periodo_form"):
        c1, c2, c3 = st.columns(3); nom, fi, ff = c1.text_input("Nombre del periodo (ej: 2026)"), c2.date_input("Fecha de inicio", ahora().date()), c3.date_input("Fecha de fin", ahora().date() + timedelta(days=270))
        if st.form_submit_button("Crear y Activar Periodo", type="primary", icon=":material/check_circle:", use_container_width=True):
            if not nom.strip(): st.error("Ingresa un nombre para el periodo.", icon=":material/error:")
            elif (ff - fi).days < 30: st.error("El periodo debe durar mínimo 1 mes.", icon=":material/error:")
            else:
                with cursor() as (con, cur):
                    cur.execute("INSERT INTO periodos(nombre,fecha_inicio,fecha_fin,activo,cerrado) VALUES(?,?,?,1,0)", (nom.strip(), to_date(fi), to_date(ff)))
                    nid = cur.lastrowid; cur.execute("UPDATE periodos SET activo=0 WHERE id!=?", (nid,))
                _clear_caches(); auditar(usuario["usuario"], f"Creo periodo {nom}", tb="periodos", rid=nid); _backup_r2("tras crear periodo", True)
                _flash(f"Periodo '{nom}' creado y activado.", "success", ":material/check_circle:"); st.rerun()
    st.divider(); st.subheader("Periodos registrados", icon=":material/list:"); df_info = info_periodo_con_alumnos()
    if df_info.empty: st.info("Aún no hay periodos creados.", icon=":material/info:")
    else: st.dataframe(df_info, use_container_width=True, hide_index=True)
    st.divider(); st.subheader("Cargar alumnos al periodo activo", icon=":material/group_add:"); p = obtener_periodo_activo()
    if p:
        st.info(f"Periodo activo: **{p['nombre']}** ({p['fecha_inicio']} - {p['fecha_fin']})", icon=":material/event:")
        if periodo_tiene_alumnos(p["id"]): st.success("El periodo ya tiene alumnos cargados.", icon=":material/check_circle:")
        else: st.warning("El periodo NO tiene alumnos. Sube el Excel aquí abajo.", icon=":material/warning:")
        _frag_importar_excel()
    else: st.warning("Primero debes crear un periodo arriba para poder cargar alumnos.", icon=":material/warning:")
    st.divider(); st.subheader("Activar otro periodo (solo no cerrados)", icon=":material/swap_horiz:"); df2 = listar_periodos(); df2 = df2[df2["cerrado"] == 0]
    if not df2.empty:
        ops = {f"{r['nombre']} ({r['fecha_inicio']} - {r['fecha_fin']})" + (" [ACTIVO]" if r["activo"] else ""): r["id"] for _, r in df2.iterrows()}
        sel = st.selectbox("Selecciona el periodo a activar", list(ops.keys()), key="act_periodo_sel")
        if confirmar_accion("activar_periodo", "Activar periodo", "¿Activar este periodo?", icon=":material/check_circle:"): _ok_rerun(*activar_periodo(ops[sel], usuario))
    else: st.info("No hay otros periodos abiertos para activar.", icon=":material/info:")
@st.fragment
def _frag_auditoria_cierre(usuario):
    st.subheader("Cierre de año escolar", icon=":material/lock_reset:"); st.warning("Al cerrar el periodo se desactivan TODOS los alumnos y se crea uno nuevo.", icon=":material/warning:"); p = obtener_periodo_activo()
    if not p: st.info("No hay periodo activo.", icon=":material/info:"); return
    st.info(f"Periodo activo: **{p['nombre']}** ({p['fecha_inicio']} - {p['fecha_fin']})", icon=":material/event:"); df_rep = reporte_cierre_anual(p["id"])
    if not df_rep.empty: st.dataframe(df_rep, use_container_width=True, hide_index=True)
    with st.container(border=True):
        st.markdown("**Paso 1: Descargar reporte anual detallado (Obligatorio)**")
        if st.button("Generar reporte anual", key="btn_desc_anual", icon=":material/summarize:", use_container_width=True):
            hojas = reporte_detallado_por_mes(p["id"])
            if not hojas: st.warning("Sin datos.", icon=":material/info:")
            else: st.download_button("Descargar Excel anual", df_a_xlsx_multilhoja(hojas), f"reporte_anual_{p['nombre']}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", icon=":material/table_view:", use_container_width=True); st.session_state["_reporte_descargado"] = True; st.toast("Reporte generado.", icon=":material/check_circle:")
    with st.container(border=True):
        st.markdown("**Paso 2: Cerrar periodo (creará uno nuevo)**"); desc = st.session_state.get("_reporte_descargado", False)
        if not desc: st.info("Debes descargar el reporte anual antes.", icon=":material/info:")
        c1, c2, c3 = st.columns(3); nn, fi, ff = c1.text_input("Nombre nuevo periodo", value=str(ahora().year + 1)), c2.date_input("Inicio nuevo", date(ahora().year + 1, 3, 1)), c3.date_input("Fin nuevo", date(ahora().year + 1, 12, 31))
        conf = st.text_input("Escribe CERRAR para confirmar")
        if confirmar_accion("cerrar_año", "Cerrar año escolar", "¿Seguro de cerrar el año escolar?", icon=":material/lock:"):
            if not desc: st.error("Primero debes descargar el reporte anual.", icon=":material/error:")
            elif conf.strip() != "CERRAR": st.error("Debes escribir exactamente CERRAR.", icon=":material/error:")
            else:
                ok, msg = cerrar_año_escolar(usuario, p["id"], nn, fi.strftime("%Y-%m-%d"), ff.strftime("%Y-%m-%d"))
                if ok: st.session_state.pop("_reporte_descargado", None); _flash(msg, "success", ":material/check_circle:"); st.rerun()
                else: st.error(msg, icon=":material/error:")
    dfc, dfp = listar_cierres_anuales(), listar_periodos_cerrados()
    if not dfc.empty: st.markdown("**Cierres anteriores:**"); st.dataframe(dfc, use_container_width=True, hide_index=True)
    if not dfp.empty: st.markdown("**Periodos cerrados:**"); st.dataframe(dfp, use_container_width=True, hide_index=True)
def _contenido_auditoria(usuario):
    t1, t2, t3 = st.tabs([":material/history: Registros", ":material/date_range: Periodos", ":material/lock_reset: Cierre de año"])
    with t1: _frag_auditoria_logs()
    with t2: _frag_auditoria_periodos(usuario)
    with t3: _frag_auditoria_cierre(usuario)
def vista_auditoria():
    if not (usuario := _req_rol("Admin")): return
    _hud("Auditoría y Periodos", "Trazabilidad del sistema, matrícula anual y cierre de año", icon="policy", badge="AUDITORÍA")
    _contenido_auditoria(usuario)
@st.fragment
def _frag_dias_crear(usuario):
    _render_flash("_dia_crear_aviso", banner=True)
    st.caption("Puedes crear varios eventos para el mismo día.")
    for k in list(st.session_state.keys()):
        if (k.startswith("dia_sec_") or k.startswith("dia_grado_")) and k not in st.session_state.get("_dia_keys_actuales", set()): del st.session_state[k]
    if "dia_tipo" not in st.session_state: st.session_state["dia_tipo"] = "Evento"
    with st.container(border=True):
        tipo = st.radio("Tipo", ["Evento", "Feriado"], key="dia_tipo", horizontal=True); c1, c2 = st.columns(2)
        fecha, desc = c1.date_input("Fecha", min_value=ahora().date(), key="dia_fecha"), c1.text_input("Descripción / Nombre del evento", key="dia_desc")
        if tipo == "Evento":
            turnos_opts = {t["nombre"]: t["id"] for t in listar_turnos()}; t_lbl = c2.selectbox("Turno", list(turnos_opts.keys()), key="dia_turno")
            hora = c2.time_input("Hora entrada", value=datetime.strptime("08:00", "%H:%M").time(), key="dia_hora").strftime("%H:%M")
        else: turnos_opts, t_lbl, hora = {"Ambos": None}, "Ambos", "00:00"; c2.info("Los feriados no tienen horario ni turno.", icon=":material/info:")
        contar_cc = st.checkbox("Contar como CLASES NORMALES (no como evento)", value=False, key="dia_contar_clases") if tipo == "Evento" else False
        alcance = st.radio("Aplica a:", ["Todo el colegio", "Solo algunas secciones"], key="dia_alcance", horizontal=True) if tipo == "Evento" else "Todo el colegio"
        keys_act, sel_secs = set(), []
        if tipo == "Evento" and alcance == "Solo algunas secciones":
            with st.expander("Seleccionar grados y secciones", expanded=True, icon=":material/checklist:"):
                for g in listar_grados():
                    kg = "dia_grado_" + str(g["id"]); keys_act.add(kg); st.checkbox("Todo " + g["nombre"], key=kg)
                    secs_g = secciones_por_grado(g["id"]); cols = st.columns(3)
                    for idx, s in enumerate(secs_g):
                        ks = f"dia_sec_{g['id']}_{s['id']}"; keys_act.add(ks)
                        if cols[idx % 3].checkbox(f"{g['nombre']} {s['nombre']}", key=ks): sel_secs.append(s["id"])
        st.session_state["_dia_keys_actuales"] = keys_act
        if confirmar_accion("dia_crear", "Crear evento", "¿Crear este día especial?", icon=":material/event_available:"):
            if not desc.strip(): st.error("Descripción requerida.", icon=":material/error:")
            elif tipo == "Evento" and alcance == "Solo algunas secciones" and not sel_secs: st.error("Selecciona al menos una sección.", icon=":material/error:")
            else:
                idt, per = turnos_opts.get(t_lbl) if tipo == "Evento" else None, obtener_periodo_activo(); pid = per["id"] if per else None
                with cursor() as (con, cur):
                    cur.execute("INSERT INTO dias_especiales(fecha,descripcion,turno_id,hora_entrada,tipo,periodo_id,contar_como_clases) VALUES(?,?,?,?,?,?,?)", (to_date(fecha), desc.strip(), idt, to_time(hora if tipo == "Evento" else "00:00"), "evento" if tipo == "Evento" else "feriado", pid, 1 if contar_cc else 0))
                    idd = cur.lastrowid
                    for sid in set(sel_secs):
                        try: cur.execute("INSERT INTO dias_especiales_secciones(dia_especial_id,seccion_id) VALUES(?,?)", (idd, sid))
                        except Exception as e:
                            if "unique" not in str(e).lower(): log.warning("dia_sec: %s", e)
                _clear_caches(); auditar(usuario["usuario"], "Creo dia especial " + desc)
                for k in list(st.session_state.keys()):
                    if k.startswith("dia_sec_") or k.startswith("dia_grado_"): del st.session_state[k]
                st.session_state.pop("_dia_keys_actuales", None); _frag_ok_rerun(True, "Evento creado.", key="_dia_crear_aviso")
@st.fragment
def _frag_dias_listar(usuario):
    _render_flash("_dia_list_aviso", banner=True)
    df = leer_df("SELECT d.id,d.fecha,d.descripcion,COALESCE(t.nombre,'Ambos') AS turno,d.hora_entrada,d.tipo,d.contar_como_clases,(SELECT GROUP_CONCAT(g.nombre||' '||s.nombre,', ') FROM dias_especiales_secciones ds JOIN secciones s ON ds.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE ds.dia_especial_id=d.id) AS secciones_aplicadas FROM dias_especiales d LEFT JOIN turnos t ON d.turno_id=t.id WHERE d.fecha>=? AND d.activo=1 ORDER BY d.fecha,d.hora_entrada", (to_date(hoy_str()),))
    if df.empty: st.info("Sin días especiales próximos.", icon=":material/info:")
    else:
        df_d = df.copy(); df_d["contar_como_clases"] = df_d["contar_como_clases"].apply(lambda x: "Clases normales" if x else "Evento"); df_d["secciones_aplicadas"] = df_d["secciones_aplicadas"].fillna("Todo el colegio"); st.dataframe(df_d, use_container_width=True, hide_index=True)
        ops = {f"{r['fecha']} {r['hora_entrada']} - {r['descripcion']}": r["id"] for _, r in df.iterrows()}; sel = st.selectbox("Eliminar", list(ops.keys())); st.warning("Esta acción es irreversible.", icon=":material/warning:")
        if confirmar_accion("del_dia", "Eliminar día especial", "¿Eliminar este día especial?", icon=":material/delete:"):
            escribir("DELETE FROM dias_especiales WHERE id=?", (ops[sel],)); _clear_caches(); auditar(usuario["usuario"], f"Elimino dia especial id={ops[sel]}")
            _frag_ok_rerun(True, "Día especial eliminado.", key="_dia_list_aviso")
def _contenido_dias_especiales(usuario):
    t1, t2 = st.tabs([":material/add_circle: Crear", ":material/event_note: Listar / Eliminar"])
    with t1: _frag_dias_crear(usuario)
    with t2: _frag_dias_listar(usuario)
def vista_dias_especiales():
    if not (usuario := _req_rol("Admin", "Direccion")): return
    _hud("Días Especiales y Feriados", "Calendario de eventos institucionales y días no laborables", icon="event", badge="CALENDARIO")
    _contenido_dias_especiales(usuario)
def _selec_al_modulo(clave, on_click_key, key_boton, rerun_scope="app"):
    al_id = st.session_state.get(on_click_key)
    if not al_id:
        idsec = _selector_grado_seccion(clave, "Elige el grado", rerun_scope=rerun_scope)
        return _selector_alumno_accion(clave, idsec, texto_boton="Seleccionar", key_boton=key_boton, on_click_key=on_click_key, rerun_scope=rerun_scope) if idsec else None
    al = _get_al(al_id)
    if not al: st.session_state.pop(on_click_key, None); _reset_selector(clave); _do_rerun(rerun_scope); return None
    return al
_JP_MOVIL_CSS = """<style>
.st-key-jp_tipo_reg div[role="radiogroup"],.st-key-jp_vista_sub div[role="radiogroup"]{display:grid!important;grid-template-columns:repeat(2,minmax(0,1fr))!important;gap:8px!important;width:100%!important}
.st-key-jp_tipo_reg div[role="radiogroup"]>label,.st-key-jp_vista_sub div[role="radiogroup"]>label,.st-key-jp_fecha_chip div[role="radiogroup"]>label,.st-key-jp_perm_dur div[role="radiogroup"]>label{margin:0!important;padding:9px 8px!important;border-radius:10px!important;border:1.5px solid rgba(148,163,184,.35)!important;background:rgba(148,163,184,.07)!important;justify-content:center!important;cursor:pointer!important;transition:all .15s ease!important}
.st-key-jp_tipo_reg div[role="radiogroup"]>label p,.st-key-jp_vista_sub div[role="radiogroup"]>label p,.st-key-jp_fecha_chip div[role="radiogroup"]>label p,.st-key-jp_perm_dur div[role="radiogroup"]>label p{font-size:0.9rem!important;font-weight:700!important;margin:0!important;white-space:normal!important;line-height:1.2!important;text-align:center!important}
.st-key-jp_tipo_reg div[role="radiogroup"]>label:has(input:checked),.st-key-jp_vista_sub div[role="radiogroup"]>label:has(input:checked),.st-key-jp_fecha_chip div[role="radiogroup"]>label:has(input:checked),.st-key-jp_perm_dur div[role="radiogroup"]>label:has(input:checked){border-color:#E87B4A!important;background:rgba(232,123,74,.18)!important;box-shadow:0 0 0 1px #E87B4A}
.st-key-jp_fecha_chip div[role="radiogroup"]{display:grid!important;grid-template-columns:repeat(3,minmax(0,1fr))!important;gap:6px!important;width:100%!important}
.st-key-jp_perm_dur div[role="radiogroup"]{display:grid!important;grid-template-columns:repeat(2,minmax(0,1fr))!important;gap:6px!important;width:100%!important}
</style>"""
def _jp_armar_motivo(preset, detalle):
    det = (detalle or "").strip()
    if preset == "Otro (escribir)": return det
    return f"{preset}: {det}" if det else preset
def _jp_selector_alumno_movil(usuario):
    al_id = st.session_state.get("jp_perm_al_id")
    if al_id:
        al = _get_al(al_id)
        if al: return al
        st.session_state.pop("jp_perm_al_id", None)
    st.markdown("**1. Busca o elige al estudiante**")
    busq = st.text_input("Buscar por apellido, nombre o DNI", key="jp_busq_rapida", placeholder="Ej: Quispe o 74105299")
    if busq and busq.strip():
        df_b = buscar_alumnos(busq.strip(), limite=8)
        if df_b.empty: st.info("Sin coincidencias con esa búsqueda.", icon=":material/search_off:")
        else:
            st.caption(f"Toca un alumno para seleccionarlo ({len(df_b)} resultado(s)):")
            for _, r in df_b.iterrows():
                lbl = f"{r['nombre_completo']} · {r['grado']} {r['seccion']} ({r['turno']}) · DNI {r['dni']}"
                if st.button(lbl, key=f"jp_pick_{r['id']}", use_container_width=True, icon=":material/person:"):
                    st.session_state["jp_perm_al_id"] = int(r["id"])
                    _reset_selector("jp_aula", "jp_aula_al_id")
                    st.rerun(scope="fragment")
    with st.expander("O elegir por Grado y Sección", expanded=False, icon=":material/school:"):
        idsec = _selector_grado_seccion("jp_aula", "Elige el grado", rerun_scope="fragment")
        if idsec:
            al_sel = _selector_alumno_lista("jp_aula", idsec, "jp_aula_al_id", rerun_scope="fragment")
            if al_sel:
                st.session_state["jp_perm_al_id"] = int(al_sel["id"])
                _reset_selector("jp_aula", "jp_aula_al_id")
                st.rerun(scope="fragment")
    return None
@st.fragment
def _frag_jp_registro_rapido(usuario):
    _render_flash("_jp_reg_aviso", banner=True)
    st.markdown(_JP_MOVIL_CSS, unsafe_allow_html=True)
    al = _jp_selector_alumno_movil(usuario)
    if not al: return
    with st.container(border=True):
        c_info, c_chg = st.columns([3.5, 1.2])
        c_info.markdown(f"**{_nombre_completo(al)}**  \n`DNI {al['dni']}` · **{al['grado']} {al['seccion']}** · Turno {al['turno']}")
        if al.get("nombre_apoderado"):
            c_info.caption(f"Apoderado: {al['nombre_apoderado']}" + (f" · Tel: {al['telefono_apoderado']}" if al.get("telefono_apoderado") else ""))
        if c_chg.button("Cambiar", key="jp_cambiar_al", use_container_width=True, icon=":material/swap_horiz:"):
            for k in ("jp_perm_al_id", "_jp_al_anul_id", "_perm_al_anul_id"): st.session_state.pop(k, None)
            st.rerun(scope="fragment")
        if (bloq := alumno_bloqueado(al["id"])):
            st.error(f"Alumno BLOQUEADO: {bloq.get('motivo') or ''}", icon=":material/block:")
    tipo_op = st.radio("Tipo de autorización", ["Justificar Falta (Hoy–48h)", "Permiso Futuro (1–7 días)"], key="jp_tipo_reg", horizontal=True, label_visibility="collapsed")
    hoy_d = ahora().date()
    if tipo_op.startswith("Justificar"):
        with st.container(border=True):
            st.caption("Evita falta injustificada si el estudiante no asistirá hoy, mañana o pasado mañana.")
            fechas_opts = [(hoy_d, f"Hoy ({hoy_d.strftime('%d/%m')})"), (hoy_d + timedelta(days=1), f"Mañana ({(hoy_d + timedelta(days=1)).strftime('%d/%m')})"), (hoy_d + timedelta(days=2), f"Pasado ({(hoy_d + timedelta(days=2)).strftime('%d/%m')})")]
            idx_f = st.radio("¿Para qué día?", [0, 1, 2], format_func=lambda i: fechas_opts[i][1], key="jp_fecha_chip", horizontal=True)
            f_obj = fechas_opts[idx_f][0]
            mot_pre = st.selectbox("Motivo rápido", ["Cita médica", "Salud / Malestar", "Motivo familiar", "Trámite / Documentos", "Otro (escribir)"], key="jp_mot_preset")
            mot_det = st.text_input("Detalle adicional" + (" *" if mot_pre == "Otro (escribir)" else " (opcional)"), key="jp_mot_det", placeholder="Ej: Atención en posta médica / observación...")
            if st.button("Registrar Justificación", type="primary", use_container_width=True, icon=":material/check_circle:", key="jp_btn_guardar"):
                mot_final = _jp_armar_motivo(mot_pre, mot_det)
                if not mot_final: st.error("Escribe el motivo de la justificación.", icon=":material/error:")
                else:
                    ok, msg = crear_justificacion_previa(al["id"], f_obj.strftime("%Y-%m-%d"), FALTA, mot_final, usuario)
                    if ok: st.session_state.pop("jp_mot_det", None)
                    _frag_ok_rerun(ok, msg, key="_jp_reg_aviso")
        df_al_jp = _safe_df(lambda: leer_df("SELECT id,fecha_objetivo,motivo,aplicada,COALESCE(creado_por,'') AS creado_por FROM justificaciones_previas WHERE alumno_id=? ORDER BY fecha_objetivo DESC LIMIT 6", (al["id"],)))
        if not df_al_jp.empty:
            st.markdown("**Últimas justificaciones de este alumno**")
            for _, r in df_al_jp.iterrows():
                ap, jid = int(r["aplicada"] or 0), int(r["id"])
                est_lbl = "✅ Aplicada" if ap == 1 else ("🚫 Anulada" if ap == -1 else "⏳ Pendiente")
                with st.container(border=True):
                    ca, cb = st.columns([3.5, 1.3])
                    ca.markdown(f"**{fmt_date(r['fecha_objetivo'])}** · {est_lbl}  \n{_esc(r['motivo'])}")
                    if ap == 0:
                        if st.session_state.get("_jp_al_anul_id") == jid:
                            cb.caption("¿Anular?")
                            cc1, cc2 = st.columns(2)
                            if cc1.button("Sí, anular", key=f"jp_al_an_ok_{jid}", type="primary", use_container_width=True):
                                st.session_state.pop("_jp_al_anul_id", None)
                                _frag_ok_rerun(*anular_justificacion_previa(jid, usuario, "Anulada desde registro rápido"), key="_jp_reg_aviso")
                            if cc2.button("Cancelar", key=f"jp_al_an_no_{jid}", use_container_width=True):
                                st.session_state.pop("_jp_al_anul_id", None); st.rerun(scope="fragment")
                        elif cb.button("Anular", key=f"jp_al_an_{jid}", icon=":material/cancel:", use_container_width=True):
                            st.session_state["_jp_al_anul_id"] = jid; st.rerun(scope="fragment")
                    elif ap == -1:
                        if cb.button("Reactivar", key=f"jp_al_re_{jid}", icon=":material/restart_alt:", use_container_width=True):
                            _frag_ok_rerun(*reactivar_justificacion_previa(jid, usuario), key="_jp_reg_aviso")
    else:
        with st.container(border=True):
            manana = hoy_d + timedelta(days=1)
            st.caption(f"Permiso anticipado para días futuros (desde mañana, máximo {MAX_DIAS_PERMISO} días).")
            dur = st.radio("Duración del permiso", ["1 día (Mañana)", "2 días", "3 días", "Elegir fechas"], key="jp_perm_dur", horizontal=True)
            if dur == "Elegir fechas":
                c1, c2 = st.columns(2)
                fi = c1.date_input("Fecha inicio", value=manana, min_value=manana, key="jp_perm_fi")
                ff = c2.date_input("Fecha fin", value=manana, min_value=manana, key="jp_perm_ff")
            else:
                dias_n = 1 if dur.startswith("1") else (2 if dur.startswith("2") else 3)
                fi, ff = manana, manana + timedelta(days=dias_n - 1)
            n_dias = (ff - fi).days + 1
            if ff < fi: st.error("La fecha fin no puede ser menor al inicio.", icon=":material/error:")
            elif n_dias > MAX_DIAS_PERMISO: st.error(f"Máximo {MAX_DIAS_PERMISO} días permitidos.", icon=":material/error:")
            else: st.info(f"Cubre del **{fi.strftime('%d/%m/%Y')}** al **{ff.strftime('%d/%m/%Y')}** ({n_dias} día{'s' if n_dias > 1 else ''})", icon=":material/date_range:")
            pm_pre = st.selectbox("Motivo rápido", ["Viaje familiar", "Salud / Reposo médico", "Representación / Evento", "Trámite / Documentos", "Otro (escribir)"], key="jp_perm_preset")
            pm_det = st.text_input("Detalle adicional" + (" *" if pm_pre == "Otro (escribir)" else " (opcional)"), key="jp_perm_det", placeholder="Ej: Viaje por motivo familiar / descanso médico...")
            if st.button("Registrar Permiso", type="primary", use_container_width=True, icon=":material/event_available:", key="jp_btn_perm_save"):
                mot_p = _jp_armar_motivo(pm_pre, pm_det)
                if not mot_p: st.error("Escribe el motivo del permiso.", icon=":material/error:")
                elif ff < fi: st.error("La fecha fin no puede ser anterior a la fecha inicio.", icon=":material/error:")
                elif n_dias > MAX_DIAS_PERMISO: st.error(f"Máximo {MAX_DIAS_PERMISO} días.", icon=":material/error:")
                else:
                    ok, msg = crear_permiso(al["id"], fi.strftime("%Y-%m-%d"), ff.strftime("%Y-%m-%d"), mot_p, usuario)
                    if ok: st.session_state.pop("jp_perm_det", None)
                    _frag_ok_rerun(ok, msg, key="_jp_reg_aviso")
        df_al_p = _safe_df(lambda: leer_df("SELECT id,fecha_inicio,fecha_fin,COALESCE(motivo,'') AS motivo,activo FROM permisos WHERE alumno_id=? ORDER BY fecha_inicio DESC LIMIT 6", (al["id"],)))
        if not df_al_p.empty:
            st.markdown("**Últimos permisos de este alumno**")
            hs = hoy_str()
            for _, r in df_al_p.iterrows():
                pid_r, act_r, fi_s, ff_s = int(r["id"]), bool(r["activo"]), fmt_date(r["fecha_inicio"]), fmt_date(r["fecha_fin"])
                est_p = "🚫 Anulado" if not act_r else ("🟢 En curso" if fi_s <= hs <= ff_s else ("⏳ Programado" if fi_s > hs else "✔️ Finalizado"))
                with st.container(border=True):
                    ca, cb = st.columns([3.5, 1.3])
                    ca.markdown(f"**{fi_s} → {ff_s}** · {est_p}  \n{_esc(r['motivo'])}")
                    if act_r and fi_s > hs:
                        if st.session_state.get("_perm_al_anul_id") == pid_r:
                            cb.caption("¿Anular?")
                            cc1, cc2 = st.columns(2)
                            if cc1.button("Sí, anular", key=f"pm_al_an_ok_{pid_r}", type="primary", use_container_width=True):
                                st.session_state.pop("_perm_al_anul_id", None)
                                _frag_ok_rerun(*eliminar_permiso(pid_r, usuario, "Anulado desde registro rápido"), key="_jp_reg_aviso")
                            if cc2.button("Cancelar", key=f"pm_al_an_no_{pid_r}", use_container_width=True):
                                st.session_state.pop("_perm_al_anul_id", None); st.rerun(scope="fragment")
                        elif cb.button("Anular", key=f"pm_al_an_{pid_r}", icon=":material/cancel:", use_container_width=True):
                            st.session_state["_perm_al_anul_id"] = pid_r; st.rerun(scope="fragment")
@st.fragment
def _frag_jp_vigentes_historial(usuario):
    _render_flash("_jp_hist_aviso", banner=True)
    st.markdown(_JP_MOVIL_CSS, unsafe_allow_html=True)
    sub = st.radio("Vista", ["Vigentes Hoy y Próximos", "Buscar en Historial"], key="jp_vista_sub", horizontal=True, label_visibility="collapsed")
    hoy_s, pas_s = hoy_str(), (ahora().date() + timedelta(days=2)).strftime("%Y-%m-%d")
    if sub.startswith("Vigentes"):
        st.markdown("**Justificaciones previas (Hoy / Mañana / Pasado)**")
        df_vig = _safe_df(lambda: leer_df("SELECT jp.id,jp.fecha_objetivo,a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,g.nombre AS grado,s.nombre AS seccion,jp.motivo,jp.aplicada FROM justificaciones_previas jp JOIN alumnos a ON jp.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE jp.fecha_objetivo BETWEEN ? AND ? ORDER BY jp.fecha_objetivo,a.apellido_paterno", (to_date(hoy_s), to_date(pas_s))))
        if df_vig.empty: st.info("Sin justificaciones previas para hoy, mañana o pasado mañana.", icon=":material/info:")
        else:
            for _, r in df_vig.iterrows():
                jid, ap = int(r["id"]), int(r["aplicada"] or 0)
                est_lbl = "✅ Aplicada" if ap == 1 else ("🚫 Anulada" if ap == -1 else "⏳ Pendiente")
                with st.container(border=True):
                    c1, c2 = st.columns([3.5, 1.3])
                    c1.markdown(f"**{r['alumno']}** · {r['grado']} {r['seccion']}  \n📅 {fmt_date(r['fecha_objetivo'])} · {est_lbl} · {_esc(r['motivo'])}")
                    if ap == 0:
                        if st.session_state.get("_jp_g_anul_id") == jid:
                            c2.caption("¿Anular?")
                            b1, b2 = st.columns(2)
                            if b1.button("Sí, anular", key=f"jp_g_ok_{jid}", type="primary", use_container_width=True):
                                st.session_state.pop("_jp_g_anul_id", None)
                                _frag_ok_rerun(*anular_justificacion_previa(jid, usuario, "Anulada desde lista vigente"), key="_jp_hist_aviso")
                            if b2.button("Cancelar", key=f"jp_g_no_{jid}", use_container_width=True):
                                st.session_state.pop("_jp_g_anul_id", None); st.rerun(scope="fragment")
                        elif c2.button("Anular", key=f"jp_g_an_{jid}", icon=":material/cancel:", use_container_width=True):
                            st.session_state["_jp_g_anul_id"] = jid; st.rerun(scope="fragment")
                    elif ap == -1:
                        if c2.button("Reactivar", key=f"jp_g_re_{jid}", icon=":material/restart_alt:", use_container_width=True):
                            _frag_ok_rerun(*reactivar_justificacion_previa(jid, usuario), key="_jp_hist_aviso")
        st.divider(); st.markdown("**Permisos vigentes hoy y próximos**")
        df_perm = _safe_df(lambda: leer_df("SELECT p.id,p.fecha_inicio,p.fecha_fin,a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,g.nombre AS grado,s.nombre AS seccion,COALESCE(p.motivo,'') AS motivo FROM permisos p JOIN alumnos a ON p.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE p.activo=1 AND p.fecha_fin>=? ORDER BY p.fecha_inicio,a.apellido_paterno LIMIT 100", (to_date(hoy_s),)))
        if df_perm.empty: st.info("Sin permisos vigentes o programados.", icon=":material/info:")
        else:
            for _, r in df_perm.iterrows():
                pid_r, fi_s, ff_s = int(r["id"]), fmt_date(r["fecha_inicio"]), fmt_date(r["fecha_fin"])
                etq = "🟢 Vigente hoy" if fi_s <= hoy_s <= ff_s else "⏳ Programado"
                with st.container(border=True):
                    c1, c2 = st.columns([3.5, 1.3])
                    c1.markdown(f"**{r['alumno']}** · {r['grado']} {r['seccion']}  \n📆 {fi_s} → {ff_s} · {etq} · {_esc(r['motivo'])}")
                    if fi_s > hoy_s:
                        if st.session_state.get("_perm_g_anul_id") == pid_r:
                            c2.caption("¿Anular?")
                            b1, b2 = st.columns(2)
                            if b1.button("Sí, anular", key=f"pm_g_ok_{pid_r}", type="primary", use_container_width=True):
                                st.session_state.pop("_perm_g_anul_id", None)
                                _frag_ok_rerun(*eliminar_permiso(pid_r, usuario, "Anulado desde lista vigente"), key="_jp_hist_aviso")
                            if b2.button("Cancelar", key=f"pm_g_no_{pid_r}", use_container_width=True):
                                st.session_state.pop("_perm_g_anul_id", None); st.rerun(scope="fragment")
                        elif c2.button("Anular", key=f"pm_g_an_{pid_r}", icon=":material/cancel:", use_container_width=True):
                            st.session_state["_perm_g_anul_id"] = pid_r; st.rerun(scope="fragment")
    else:
        c1, c2, c3 = st.columns([1.3, 1.2, 2])
        tipo_h = c1.selectbox("Módulo", ["Justificaciones", "Permisos"], key="jp_hist_mod")
        est_ops = ["Todas", "Pendientes", "Aplicadas", "Anuladas"] if tipo_h == "Justificaciones" else ["Todos", "Activos", "Inactivos"]
        fe = c2.selectbox("Estado", est_ops, key="jp_hist_est")
        ft = c3.text_input("DNI o apellido", key="jp_hist_txt", placeholder="Ej: 74105299 o Quispe")
        if fe in ("Todas", "Todos") and not ft.strip():
            st.caption("Elige un estado o escribe un DNI/apellido para consultar el historial.")
        elif tipo_h == "Justificaciones":
            q, params = 'SELECT jp.fecha_objetivo AS Fecha,a.dni AS DNI,a.apellido_paterno||\' \'||COALESCE(a.apellido_materno,\'\')||\', \'||a.nombres AS Alumno,g.nombre AS Grado,s.nombre AS Seccion,jp.motivo AS Motivo,CASE WHEN jp.aplicada=1 THEN \'Aplicada\' WHEN jp.aplicada=-1 THEN \'Anulada\' ELSE \'Pendiente\' END AS Estado,COALESCE(jp.creado_por,\'\') AS "Creado por" FROM justificaciones_previas jp JOIN alumnos a ON jp.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE 1=1', []
            if fe in ("Pendientes", "Aplicadas", "Anuladas"): q += f" AND jp.aplicada={ {'Pendientes': 0, 'Aplicadas': 1, 'Anuladas': -1}[fe] }"
            if ft.strip(): pat = "%" + ft.strip() + "%"; q += " AND (a.dni LIKE ? OR a.apellido_paterno LIKE ? OR a.apellido_materno LIKE ?)"; params += [pat, pat, pat]
            df_all = _safe_df(lambda: leer_df(q + " ORDER BY jp.fecha_objetivo DESC,a.apellido_paterno LIMIT 300", params))
            if df_all.empty: st.info("Sin resultados con esos filtros.", icon=":material/search_off:")
            else: st.caption(f"**{len(df_all)}** registro(s)"); st.dataframe(df_all, use_container_width=True, hide_index=True)
        else:
            q, params = "SELECT p.fecha_inicio AS Inicio,p.fecha_fin AS Fin,a.dni AS DNI,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno,g.nombre AS Grado,s.nombre AS Seccion,COALESCE(p.motivo,'') AS Motivo,CASE WHEN p.activo=1 THEN 'Activo' ELSE 'Anulado' END AS Estado FROM permisos p JOIN alumnos a ON p.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE 1=1", []
            if fe == "Activos": q += " AND p.activo=1"
            elif fe == "Inactivos": q += " AND p.activo=0"
            if ft.strip(): pat = "%" + ft.strip() + "%"; q += " AND (a.dni LIKE ? OR a.apellido_paterno LIKE ? OR a.apellido_materno LIKE ?)"; params += [pat, pat, pat]
            df_all = _safe_df(lambda: leer_df(q + " ORDER BY p.fecha_inicio DESC,a.apellido_paterno LIMIT 300", params))
            if df_all.empty: st.info("Sin resultados con esos filtros.", icon=":material/search_off:")
            else: st.caption(f"**{len(df_all)}** registro(s)"); st.dataframe(df_all, use_container_width=True, hide_index=True)
def vista_justificaciones_permisos():
    if not (u := _req_rol("Admin", "Direccion", "Auxiliar")): return
    _hud("Justificaciones y Permisos", "Registro rápido móvil y control preventivo de inasistencias", icon="event_available", badge="AUTORIZACIONES")
    hoy_d, pas_d = to_date(hoy_str()), to_date((ahora().date() + timedelta(days=2)).strftime("%Y-%m-%d"))
    r1 = _cur_one("SELECT COUNT(*) AS n FROM justificaciones_previas WHERE aplicada=0 AND fecha_objetivo BETWEEN ? AND ?", (hoy_d, pas_d))
    r2 = _cur_one("SELECT COUNT(*) AS n FROM permisos WHERE activo=1 AND fecha_inicio<=? AND fecha_fin>=?", (hoy_d, hoy_d))
    r3 = _cur_one("SELECT COUNT(*) AS n FROM permisos WHERE activo=1 AND fecha_inicio>?", (hoy_d,))
    _kpis([("Justif. Pendientes", r1["n"] if r1 else 0), ("Permisos Hoy", r2["n"] if r2 else 0), ("Permisos Próximos", r3["n"] if r3 else 0)])
    t1, t2 = st.tabs([":material/bolt: Registrar Rápido", ":material/list_alt: Vigentes e Historial"])
    with t1: _frag_jp_registro_rapido(u)
    with t2: _frag_jp_vigentes_historial(u)
def _bk_key_valida(clave):
    ek = os.environ.get("BACKUP_ADMIN_KEY", "").strip()
    if ek: return secrets.compare_digest(clave, ek)
    r = _cur_one("SELECT valor FROM config WHERE clave=?", ("backup_key_hash",))
    return bool(r and r["valor"] and verificar_password(clave, r["valor"]))
def _bk_tiene_clave():
    if os.environ.get("BACKUP_ADMIN_KEY", "").strip(): return True
    r = _cur_one("SELECT valor FROM config WHERE clave=?", ("backup_key_hash",))
    return bool(r and r["valor"])
def _bk_log(archivo, msg):
    limpio = re.sub(r"[\r\n]+", " ", str(msg))
    with open(archivo, "a", encoding="utf-8") as f: f.write(limpio + "\n")
def _contenido_backup(usuario):
    archivo_log = "historial_backups.txt"
    with st.expander("Historial de resguardos automáticos (09:00 AM y 03:00 PM)", expanded=True, icon=":material/history:"):
        if os.path.exists(archivo_log):
            with open(archivo_log, "r", encoding="utf-8", errors="replace") as f: ultimos = f.readlines()[-10:]
            for l in reversed(ultimos): tl = l.strip().replace("✅", "EXITOSO:").replace("❌", "ERROR:"); (st.success if "EXITOSO" in tl else (st.error if "ERROR" in tl else st.info))(tl)
        else: st.warning("Aún no se ha registrado ningún respaldo en este servidor.", icon=":material/info:")
    st.subheader("Acciones de Administrador", icon=":material/security:")
    if not _bk_tiene_clave():
        st.info("Configura una clave maestra de respaldo (mínimo 8 caracteres).", icon=":material/key:")
        with st.form("bk_setup_frm", clear_on_submit=True):
            k1, k2 = st.text_input("Nueva clave de respaldo", type="password"), st.text_input("Confirmar clave", type="password")
            if st.form_submit_button("Guardar clave de respaldo", type="primary", use_container_width=True, icon=":material/save:"):
                if len(k1) < 8: st.error("Mínimo 8 caracteres.", icon=":material/error:")
                elif k1 != k2: st.error("Las claves no coinciden.", icon=":material/error:")
                else:
                    escribir("INSERT INTO config(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor", ("backup_key_hash", hashear_password(k1)))
                    _clear_caches(); auditar(usuario["usuario"], "Configuro clave de backup"); st.session_state["_bk_unlock"] = {"uid": usuario["id"], "ts": time.time()}; st.rerun()
        return
    bk_u, rl_k = st.session_state.get("_bk_unlock"), f"{usuario['id']}:{_ip()}"
    if not (bk_u and bk_u.get("uid") == usuario["id"] and (time.time() - bk_u.get("ts", 0)) < 900):
        if not _rl_check(_BK_RL, rl_k, limit=5, win=300): st.error("Demasiados intentos fallidos. Espera 5 minutos.", icon=":material/lock:"); return
        with st.form("bk_unlock_frm", clear_on_submit=True):
            clave_in = st.text_input("Clave de respaldo:", type="password", placeholder="Clave secreta...")
            if st.form_submit_button("Desbloquear zona R2", type="primary", icon=":material/lock_open:", use_container_width=True):
                if _bk_key_valida(clave_in):
                    _rl_clear(_BK_RL, rl_k); st.session_state["_bk_unlock"] = {"uid": usuario["id"], "ts": time.time()}; st.rerun()
                else:
                    _rl_hit(_BK_RL, rl_k, win=300); auditar(usuario["usuario"], "Intento fallido clave de respaldo"); st.error("Clave de respaldo incorrecta.", icon=":material/error:")
        st.info("Zona bloqueada. Ingresa la clave para habilitar respaldo y restauración.", icon=":material/lock:"); return
    st.success("Acceso concedido.", icon=":material/lock_open:"); c1, c2 = st.columns(2)
    with c1.container(border=True):
        st.markdown("**Forzar Respaldo a R2**"); st.caption("Sube la BD actual a Cloudflare R2.")
        if st.button("Subir Base de Datos a R2 AHORA", type="primary", use_container_width=True, icon=":material/cloud_upload:"):
            with st.spinner("Subiendo..."):
                try: subir_bd(DB_PATH); _bk_log(archivo_log, f"[{ahora().strftime('%Y-%m-%d %H:%M')}] EXITOSO: Backup MANUAL a R2 (por {usuario['usuario']})"); _flash("Base de datos subida a R2.", "success", ":material/check_circle:"); st.rerun()
                except Exception as e: _bk_log(archivo_log, f"[{ahora().strftime('%Y-%m-%d %H:%M')}] ERROR: Fallo en backup MANUAL: {e}"); st.error(f"Error al subir: {e}", icon=":material/error:")
    with c2.container(border=True):
        st.markdown("**Descargar Copia Local (.db)**"); st.caption("Resguardo directo en tu equipo.")
        try:
            with open(DB_PATH, "rb") as f: st.download_button("Descargar asistencia.db", data=f.read(), file_name=f"respaldo_local_{ahora().strftime('%Y%m%d_%H%M')}.db", mime="application/x-sqlite3", use_container_width=True, icon=":material/download:")
        except Exception as e: st.error(f"No se pudo leer el archivo: {e}", icon=":material/error:")
    with st.container(border=True):
        st.subheader("Restaurar desde R2", icon=":material/restore:")
        if st.button("Buscar backups disponibles", icon=":material/search:"):
            with st.spinner("Buscando..."): from sync import listar_backups_r2; st.session_state["_backups_r2"] = listar_backups_r2()
        if st.session_state.get("_backups_r2") is not None:
            bks = st.session_state["_backups_r2"]
            if not bks: st.info("No se encontraron backups.", icon=":material/info:")
            else:
                ops = {f"{b['fecha'].strftime('%Y-%m-%d %H:%M')}": b['key'] for b in bks}; sel = st.selectbox("Selecciona:", list(ops.keys()))
                if confirmar_accion("restaurar_bd", "Restaurar Backup", "¿Restaurar esta copia? La app se reiniciará.", icon=":material/restore:"):
                    with st.spinner("Descargando y restaurando..."):
                        from sync import descargar_bd_especifica
                        if descargar_bd_especifica(ops[sel], DB_PATH):
                            _clear_caches(); st.cache_resource.clear(); aplicar_schema(); _asegurar_schema_toe(); escribir("UPDATE sesiones SET activo=0")
                            u_res = _cur_one("SELECT id,rol,activo FROM usuarios WHERE LOWER(usuario)=?", (usuario["usuario"],))
                            if u_res and u_res["activo"] == 1 and u_res["rol"] == "Admin": _crear_sesion(u_res["id"])
                            else: cerrar_sesion()
                            _flash("Base de datos restaurada correctamente.", "success", ":material/check_circle:"); st.rerun()
                        else: st.error("Error al restaurar. Revisa los logs.", icon=":material/error:")
    with st.container(border=True):
        st.subheader("Limpiar Backups Antiguos en R2", icon=":material/delete_sweep:")
        m_r2, chk_r2 = st.slider("Eliminar backups de más de (meses):", min_value=3, max_value=24, value=6, key="slider_meses_r2"), st.checkbox("Entiendo que esto borrará archivos de R2 permanentemente.", key="check_limpiar_r2")
        if st.button("Eliminar Backups Antiguos de R2", type="primary", use_container_width=True, disabled=not chk_r2, key="btn_limpiar_r2", icon=":material/delete_forever:"):
            with st.spinner("Limpiando R2..."):
                from sync import limpiar_backups_antiguos_r2; bor = limpiar_backups_antiguos_r2(m_r2)
                if bor == -1: st.error("Error al limpiar backups.", icon=":material/error:")
                elif bor == 0: st.info("No hay backups tan antiguos para borrar.", icon=":material/info:")
                else: _flash(f"Limpieza exitosa: {bor} backups eliminados.", "success", ":material/check_circle:"); st.rerun()
def vista_backup():
    if not (usuario := _req_rol("Admin")): return
    _hud("Backup y Respaldo R2", "Sincronización en la nube, descarga local y restauración", icon="cloud_sync", badge="RESPALDO")
    _contenido_backup(usuario)
def filtros_grado_seccion_nombre(clave, placeholder="Buscar"):
    c1, c2, c3 = st.columns([2, 2, 3]); g = c1.selectbox("Grado", [{"id": None, "nombre": "Todos"}] + listar_grados(), format_func=lambda x: x["nombre"], key=clave + "_g")
    secs = ([{"id": None, "nombre": "Todas"}] + secciones_por_grado(g["id"])) if (g and g["id"]) else [{"id": None, "nombre": "Todas"}]
    s, t = c2.selectbox("Sección", secs, format_func=lambda x: x["nombre"], key=clave + "_s"), c3.text_input("Buscar", placeholder=placeholder, key=clave + "_t")
    return g["id"] if g else None, s["id"] if (g and g["id"] and s) else None, t.strip()
_GLASS_CSS = """<style>header[data-testid="stHeader"],[data-testid="stToolbar"],[data-testid="stDecoration"],[data-testid="collapsedControl"],section[data-testid="stSidebar"],#MainMenu,footer,[data-testid="stStatusWidget"],div[class^="viewerBadge"],div[class*="viewerBadge"],a[href*="streamlit.io"],iframe[title="streamlit_app"]{display:none !important;visibility:hidden !important} span[data-testid="stIconMaterial"],span[data-testid="stIconMaterial"] *,.material-symbols-rounded,.material-symbols-rounded *,[class*="material-symbols"],[class*="material-icons"],[class*="MaterialIcon"]{font-family:'Material Symbols Rounded','Material Icons',sans-serif !important;font-weight:normal !important;font-style:normal !important;font-size:24px !important;line-height:1 !important;letter-spacing:normal !important;text-transform:none !important;display:inline-block !important;white-space:nowrap !important;word-wrap:normal !important;direction:ltr !important;-webkit-font-feature-settings:'liga' !important;-webkit-font-smoothing:antialiased !important} .stApp{background-color:#0f172a !important;background-image:radial-gradient(circle at 15% 50%,rgba(232,123,74,.15),transparent 40%),radial-gradient(circle at 85% 30%,rgba(196,86,42,.15),transparent 40%),radial-gradient(circle at 50% 90%,rgba(232,123,74,.10),transparent 40%) !important} @media(prefers-color-scheme:light){.stApp{background-color:#F4F6F9 !important;background-image:radial-gradient(circle at 15% 50%,rgba(232,123,74,.10),transparent 40%),radial-gradient(circle at 85% 30%,rgba(196,86,42,.10),transparent 40%) !important}} .block-container{padding:0 !important;display:flex !important;flex-direction:column !important;justify-content:center !important;min-height:100vh !important;min-height:100dvh !important} @media(max-width:768px){.block-container{justify-content:center !important;padding-top:15vh !important;padding-bottom:0 !important}} div[data-testid="stForm"]{background:rgba(255,255,255,.05) !important;background-color:rgba(255,255,255,.05) !important;backdrop-filter:blur(20px) !important;-webkit-backdrop-filter:blur(20px) !important;border:1px solid rgba(255,255,255,.15) !important;border-radius:24px !important;padding:40px !important;box-shadow:0 30px 60px rgba(0,0,0,.2),inset 0 1px 0 rgba(255,255,255,.2) !important} @media(prefers-color-scheme:light){div[data-testid="stForm"]{background:rgba(255,255,255,.6) !important;background-color:rgba(255,255,255,.6) !important;border:1px solid rgba(255,255,255,.8) !important;box-shadow:0 30px 60px rgba(0,0,0,.05),inset 0 1px 0 rgba(255,255,255,.8) !important}} .glass-title{text-align:center;font-size:32px;font-weight:900;margin-bottom:5px;letter-spacing:-0.5px}.glass-subtitle{text-align:center;font-size:14px;color:rgba(255,255,255,.6);margin-bottom:30px} @media(prefers-color-scheme:light){.glass-subtitle{color:#555}} .stTextInput input{border-radius:12px !important;border:1px solid rgba(255,255,255,.1) !important;padding:14px 16px !important;font-size:15px !important;background:rgba(0,0,0,.2) !important;color:#FFF !important;transition:all .3s ease !important} .stTextInput input::placeholder{color:rgba(255,255,255,.3) !important} @media(prefers-color-scheme:light){.stTextInput input{background:rgba(255,255,255,.8) !important;border:1px solid rgba(0,0,0,.1) !important;color:#111 !important}.stTextInput input::placeholder{color:#999 !important}} .stTextInput input:focus{border-color:#E87B4A !important;box-shadow:0 0 0 3px rgba(232,123,74,.3) !important} div[data-testid="stForm"] label{font-size:12px !important;font-weight:700 !important;text-transform:uppercase !important;letter-spacing:.05em !important;color:rgba(255,255,255,.8) !important;margin-bottom:5px !important} @media(prefers-color-scheme:light){div[data-testid="stForm"] label{color:#333 !important}} div[data-testid="stForm"] .stFormSubmitButton>button{background:linear-gradient(135deg,#E87B4A 0%,#D66535 100%) !important;color:#FFF !important;font-weight:800 !important;font-size:15px !important;padding:14px !important;border-radius:12px !important;border:none !important;margin-top:15px !important;box-shadow:0 8px 20px rgba(232,123,74,.4) !important;transition:all .2s ease !important} div[data-testid="stForm"] .stFormSubmitButton>button:hover{transform:translateY(-2px) !important;box-shadow:0 12px 25px rgba(232,123,74,.6) !important}</style>"""
def _vista_setup_inicial():
    st.markdown(_GLASS_CSS, unsafe_allow_html=True)
    with st.columns([1, 1.2, 1])[1]:
        with st.form("setup_admin_form", clear_on_submit=False):
            st.markdown('<div class="glass-title"><span style="color:#111111;" class="txt-asis">toece</span><span style="color:#E87B4A;">yarina</span></div><div class="glass-subtitle">Configuración Inicial · Crea el Administrador Principal</div><style>@media(prefers-color-scheme:dark){.txt-asis{color:#FFFFFF !important}}</style>', unsafe_allow_html=True)
            u = st.text_input("Usuario Admin", value="admin")
            nom = st.text_input("Nombres y Apellidos", value="Administrador")
            p1, p2 = st.text_input("Contraseña (mín. 8 caracteres)", type="password"), st.text_input("Confirmar contraseña", type="password")
            if st.form_submit_button("Crear Administrador Principal", use_container_width=True, icon=":material/admin_panel_settings:"):
                un = (u or "").strip().lower()
                if not re.fullmatch(r"[a-z0-9._-]{3,32}", un): st.error("Usuario inválido (3-32 chars: a-z, 0-9, . _ -).", icon=":material/error:")
                elif not nom.strip(): st.error("Ingresa nombres.", icon=":material/error:")
                elif len(p1) < 8: st.error("Mínimo 8 caracteres.", icon=":material/error:")
                elif p1 != p2: st.error("Las contraseñas no coinciden.", icon=":material/error:")
                else:
                    uid = None
                    with cursor() as (con, cur):
                        cur.execute("SELECT COUNT(*) AS n FROM usuarios")
                        if (cur.fetchone()["n"] or 0) == 0:
                            cur.execute("INSERT INTO usuarios(usuario,password,rol,nombres,debe_cambiar_password,es_principal,activo) VALUES(?,?,'Admin',?,0,1,1)", (un, hashear_password(p1), nom.strip()))
                            uid = cur.lastrowid
                    _clear_caches()
                    if uid:
                        row = _cur_one("SELECT * FROM usuarios WHERE id=?", (uid,))
                        _crear_sesion(uid); st.session_state["user"] = _safe_user(row); auditar(un, "Setup inicial Admin")
                    st.rerun()
def vista_login():
    st.markdown(_GLASS_CSS, unsafe_allow_html=True)
    with st.columns([1, 1.2, 1])[1]:
        with st.form("login_form", clear_on_submit=False):
            st.markdown('<div class="glass-title"><span style="color:#111111;" class="txt-asis">toece</span><span style="color:#E87B4A;">yarina</span></div><div class="glass-subtitle">Sistema de Asistencia y TOE · I.E. Yarinacocha</div><style>@media(prefers-color-scheme:dark){.txt-asis{color:#FFFFFF !important}}</style>', unsafe_allow_html=True)
            usuario, password = st.text_input("Usuario", placeholder="Ej: admin"), st.text_input("Contraseña", type="password", placeholder="••••••••")
            if st.form_submit_button("Ingresar al sistema", use_container_width=True, icon=":material/login:"):
                datos, err = autenticar(usuario, password)
                if datos: st.query_params.clear(); _crear_sesion(datos["id"]); st.session_state["user"] = datos; auditar(datos["usuario"], "Login"); st.rerun()
                else: st.error(err or "Credenciales incorrectas.", icon=":material/error:")
def vista_cambio_password_obligatorio():
    usuario = st.session_state["user"]; _hud("Cambio Obligatorio de Contraseña", "Seguridad de cuenta · Actualiza tu clave temporal", icon="key", badge="SEGURIDAD")
    st.warning("Tu cuenta tiene una contraseña temporal.", icon=":material/warning:")
    with st.columns([1, 1.2, 1])[1]:
        with st.form("cambio_pwd"): nueva, conf = st.text_input("Nueva contraseña", type="password"), st.text_input("Confirmar", type="password"); ok = st.form_submit_button("Cambiar contraseña", type="primary", use_container_width=True, icon=":material/save:")
        if ok:
            if len(nueva) < 6: st.error("Mínimo 6 caracteres.", icon=":material/error:")
            elif nueva != conf: st.error("No coinciden.", icon=":material/error:")
            else:
                escribir("UPDATE usuarios SET password=?,debe_cambiar_password=0 WHERE id=?", (hashear_password(nueva), usuario["id"]))
                _revocar_sesiones_usuario(usuario["id"]); _crear_sesion(usuario["id"])
                st.session_state["user"]["debe_cambiar_password"] = 0; auditar(usuario["usuario"], "Cambio pwd obligatorio"); st.rerun()
def vista_mi_cuenta():
    _hud("Mi Cuenta", "Perfil de operador, secciones asignadas y registro de seguridad", icon="account_circle", badge="OPERADOR")
    usuario = st.session_state["user"]; inicial = (usuario["nombres"] or "?")[0].upper()
    st.markdown(f'<div class="perfil-bloque"><div class="perfil-hero" style="margin-bottom:0;"><div class="hero-avatar">{_esc(inicial)}</div><div class="hero-info"><div class="hero-nombre">{_esc(usuario["nombres"])}</div><div class="hero-meta">Usuario: {_esc(usuario["usuario"])} &nbsp;|&nbsp; Rol: {_esc(usuario["rol"])}</div><div class="hero-meta">Último login: {_esc(usuario.get("ultimo_login") or "Nunca")}</div></div></div></div>', unsafe_allow_html=True)
    if usuario["rol"] == "Auxiliar":
        df_s = leer_df("SELECT g.nombre AS grado,s.nombre AS seccion,t.nombre AS turno FROM auxiliar_secciones a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE a.usuario_id=? ORDER BY g.nombre,s.nombre", (usuario["id"],))
        st.subheader("Mis secciones asignadas", icon=":material/groups:")
        if df_s.empty: st.warning("No tienes secciones asignadas.", icon=":material/warning:")
        else: st.dataframe(df_s, use_container_width=True, hide_index=True)
    c_act, c_pwd = st.columns([1.3, 1])
    with c_act.container(border=True):
        st.subheader("Mi actividad reciente", icon=":material/history:")
        df_act = leer_df("SELECT accion,fecha FROM auditoria WHERE usuario=? ORDER BY id DESC LIMIT 10", (usuario["usuario"],))
        if df_act.empty: st.info("Sin actividad reciente.", icon=":material/info:")
        else: st.dataframe(df_act, use_container_width=True, hide_index=True)
    with c_pwd.container(border=True):
        st.subheader("Cambiar contraseña", icon=":material/key:")
        with st.form("cambiar_mi_pwd"):
            act, nue, conf = st.text_input("Contraseña actual", type="password"), st.text_input("Nueva contraseña", type="password"), st.text_input("Confirmar nueva contraseña", type="password")
            if st.form_submit_button("Actualizar contraseña", type="primary", icon=":material/save:", use_container_width=True):
                row_p = _cur_one("SELECT password FROM usuarios WHERE id=?", (usuario["id"],))
                if not (row_p and verificar_password(act, row_p["password"])): st.error("Contraseña actual incorrecta.", icon=":material/error:")
                elif len(nue) < 6: st.error("Mínimo 6 caracteres.", icon=":material/error:")
                elif nue != conf: st.error("No coinciden.", icon=":material/error:")
                else:
                    escribir("UPDATE usuarios SET password=? WHERE id=?", (hashear_password(nue), usuario["id"]))
                    _revocar_sesiones_usuario(usuario["id"]); _crear_sesion(usuario["id"])
                    auditar(usuario["usuario"], "Cambio su contraseña"); _flash("Contraseña actualizada.", "success", ":material/check_circle:"); st.rerun()
    if st.button("Cerrar sesión", icon=":material/logout:"): cerrar_sesion(); st.rerun()
@st.fragment
def _frag_inc_alertas(usuario):
    _render_flash("_toe_alerta_aviso", banner=True)
    df_sv = _safe_df(lambda: leer_df("SELECT s.id,a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,g.nombre AS grado,se.nombre AS seccion,s.tipo,s.fecha_inicio,COALESCE(s.fecha_fin,'-') AS fecha_fin,s.motivo,s.alumno_id FROM suspensiones s JOIN alumnos a ON s.alumno_id=a.id JOIN secciones se ON a.seccion_id=se.id JOIN grados g ON se.grado_id=g.id WHERE s.activo=1 ORDER BY s.id DESC"))
    df_24 = _safe_df(lambda: leer_df("SELECT i.id,i.fecha,i.hora,i.plazo_24h_limite,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,g.nombre AS grado,s.nombre AS seccion,i.gravedad,i.codigo_ds,i.tipificacion,i.registrado_por FROM incidencias i JOIN alumnos a ON i.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE i.gravedad IN ('Grave','Muy Grave') AND i.notificado_direccion=0 AND i.estado!='Anulada' ORDER BY i.id DESC"))
    df_com = _safe_df(lambda: leer_df("SELECT i.id,i.fecha,i.fecha_limite_comite,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,i.codigo_ds,i.tipificacion,i.descripcion_objetiva FROM incidencias i JOIN alumnos a ON i.alumno_id=a.id WHERE i.duda_comite=1 AND i.comite_resuelto=0 AND i.estado!='Anulada' ORDER BY i.id DESC"))
    df_rec = _safe_df(lambda: leer_df("SELECT r.id,r.fecha_solicitud,r.fecha_limite_resolucion,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,r.solicitante,r.fundamento,r.estado FROM reconsideraciones r JOIN alumnos a ON r.alumno_id=a.id ORDER BY r.id DESC"))
    _kpis([("Medidas Activas", len(df_sv)), ("Alertas 24h Dirección", len(df_24)), ("Pendientes Comité", len(df_com)), ("Reconsideraciones", len(df_rec))])
    st.subheader("Suspensiones y Medidas Activas", icon=":material/gavel:")
    if df_sv.empty: st.success("No hay suspensiones ni medidas sancionadoras vigentes.", icon=":material/check_circle:")
    else:
        st.dataframe(df_sv.drop(columns=["alumno_id"]), use_container_width=True, hide_index=True)
        if usuario["rol"] in ("Admin", "Direccion"):
            c1, c2 = st.columns([2, 2])
            ops_s = {f"#{r['id']} - {r['alumno']} ({r['tipo']})": int(r["id"]) for _, r in df_sv.iterrows()}
            s_sel = c1.selectbox("Seleccionar medida para levantar", list(ops_s.keys()), key="toe_lev_sel")
            m_lev = c2.text_input("Motivo de levantamiento", key="toe_lev_mot")
            if st.button("Levantar medida seleccionada", key="toe_lev_btn", icon=":material/lock_open:", use_container_width=True): _frag_ok_rerun(*levantar_suspension(ops_s[s_sel], usuario, m_lev), key="_toe_alerta_aviso")
    st.divider(); st.subheader("Faltas Graves/Muy Graves pendientes de atención en Dirección (Plazo 24h - Num. 8.2)", icon=":material/schedule:")
    if df_24.empty: st.info("Sin reportes pendientes de atención en Dirección.", icon=":material/info:")
    else:
        st.dataframe(df_24, use_container_width=True, hide_index=True)
        if usuario["rol"] in ("Admin", "Direccion"):
            ops_24 = {f"#{r['id']} - {r['alumno']} ({r['gravedad']})": int(r["id"]) for _, r in df_24.iterrows()}
            c1, c2 = st.columns([3, 1]); s24 = c1.selectbox("Marcar como atendido por Dirección", list(ops_24.keys()), key="toe_24_sel")
            if c2.button("Marcar atendido", key="toe_24_btn", type="primary", icon=":material/verified:", use_container_width=True):
                escribir("UPDATE incidencias SET notificado_direccion=1,notificado_direccion_en=?,estado='Con Medida' WHERE id=?", (timestamp_str(), ops_24[s24]))
                _frag_ok_rerun(True, "Reporte atendido.", key="_toe_alerta_aviso")
    st.divider(); st.subheader("Casos en Evaluación por Comité de Bienestar (Plazo 3 días hábiles - Num. 7.2)", icon=":material/groups:")
    if df_com.empty: st.info("No hay casos pendientes de dirimir por el Comité.", icon=":material/info:")
    else:
        st.dataframe(df_com, use_container_width=True, hide_index=True)
        if usuario["rol"] in ("Admin", "Direccion"):
            ops_c = {f"#{r['id']} - {r['alumno']}": int(r["id"]) for _, r in df_com.iterrows()}
            sc = st.selectbox("Caso a dirimir", list(ops_c.keys()), key="toe_com_sel")
            gf_c = st.radio("Calificación final del Comité", ["Leve", "Grave", "Muy Grave"], horizontal=True, key="toe_com_gf")
            md_c = st.text_input("Medida determinada", key="toe_com_md")
            if st.button("Dirimir caso", key="toe_com_btn", type="primary", icon=":material/gavel:"):
                row_c = _cur_one("SELECT codigo_ds,tipificacion FROM incidencias WHERE id=?", (ops_c[sc],))
                ok, msg, avisos = resolver_duda_comite(ops_c[sc], gf_c, row_c["codigo_ds"], row_c["tipificacion"], md_c, usuario)
                _frag_ok_rerun(ok, msg, key="_toe_alerta_aviso")
    st.divider(); st.subheader("Reconsideraciones de Separación Definitiva (Plazo 5 días hábiles - Num. 9.2)", icon=":material/balance:")
    if df_rec.empty: st.info("Sin solicitudes de reconsideración.", icon=":material/info:")
    else: st.dataframe(df_rec, use_container_width=True, hide_index=True)
@st.fragment
def _frag_inc_registrar(usuario):
    busq = st.text_input("Buscar alumno por nombre o DNI", key="toe_reg_busq", placeholder="Ej: 74105299 o Perez")
    if busq:
        df_b = buscar_alumnos(busq, limite=10)
        if df_b.empty: st.warning("No se encontraron alumnos.", icon=":material/search_off:")
        else:
            ops_a = {f"{r['nombre_completo']} — {r['grado']} {r['seccion']} (DNI {r['dni']})": int(r["id"]) for _, r in df_b.iterrows()}
            sel_a = st.selectbox("Selecciona estudiante", list(ops_a.keys()), key="toe_reg_sel"); al_sel = _get_al(ops_a[sel_a])
            if al_sel: _render_form_incidencia(al_sel, usuario, kp="toe_vista", rerun_scope="fragment")
@st.fragment
def _frag_inc_historial():
    fg = st.selectbox("Filtrar por gravedad", ["Todas", "Leve", "Grave", "Muy Grave"], key="toe_hist_fg")
    w_fg, p_fg = ("" if fg == "Todas" else "WHERE i.gravedad=?"), (() if fg == "Todas" else (fg,))
    df_h = _safe_df(lambda: leer_df(f"SELECT i.id,i.fecha,i.hora,a.dni,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS alumno,g.nombre AS grado,s.nombre AS seccion,i.gravedad,i.codigo_ds,i.tipificacion,i.medida_detalle,i.estado,i.registrado_por FROM incidencias i JOIN alumnos a ON i.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id {w_fg} ORDER BY i.id DESC LIMIT 200", p_fg))
    if df_h.empty: st.info("Sin incidencias registradas.", icon=":material/info:")
    else:
        st.dataframe(df_h, use_container_width=True, hide_index=True); c_e1, c_e2 = st.columns(2)
        c_e1.download_button("Exportar Historial Excel", _df_a_xlsx_cached(df_h, "Incidencias_TOE"), f"incidencias_toe_{hoy_str()}.xlsx", icon=":material/table_view:", use_container_width=True)
        ops_pdf = {f"#{r['id']} - {r['alumno']} ({r['fecha']} - {r['gravedad']})": int(r["id"]) for _, r in df_h.head(50).iterrows()}
        sel_pdf = c_e2.selectbox("Seleccionar incidencia para Acta PDF", list(ops_pdf.keys()), key="toe_hist_pdf_sel"); pdf_a = generar_acta_incidencia_pdf(ops_pdf[sel_pdf])
        if pdf_a: st.download_button("Descargar Acta Formal PDF (Num. 8.2)", pdf_a, f"acta_incidencia_{ops_pdf[sel_pdf]}.pdf", "application/pdf", type="primary", icon=":material/picture_as_pdf:", use_container_width=True)
def vista_incidencias():
    if not (usuario := _req_rol("Admin", "Direccion", "Auxiliar")): return
    _hud("Centro de Gestión TOE", "Disciplina escolar y medidas correctivas · D.S. N° 021-2026-MINEDU", icon="gavel", badge="D.S. 021-2026")
    _expirar_suspensiones_vencidas()
    t1, t2, t3, t4 = st.tabs([":material/notifications_active: Alertas y Medidas", ":material/add_alert: Registrar Incidencia", ":material/history_edu: Historial y Actas", ":material/menu_book: Normativa D.S. 021-2026"])
    with t1: _frag_inc_alertas(usuario)
    with t2: _frag_inc_registrar(usuario)
    with t3: _frag_inc_historial()
    with t4:
        st.subheader("Reglas automáticas según D.S. N° 021-2026-MINEDU", icon=":material/gavel:")
        for reg, ic in [("3 faltas leves -> Escala automáticamente a Falta Grave por reincidencia (Num. 7.3.1.b) + Suspensión temporal de 3 días hábiles (Num. 8.3.2.a).", ":material/trending_up:"), ("1 falta grave -> Suspensión temporal automática de 3 días hábiles (Num. 8.3.2.a) + Alerta a Dirección (plazo 24h - Num. 8.2) + Citación formal al apoderado (Num. 9.1.b).", ":material/report:"), ("3 faltas graves -> Escala automáticamente a Falta Muy Grave por reiteración.", ":material/priority_high:"), ("2 suspensiones en el año -> Activa automáticamente Matrícula Condicional (Num. 8.3.2.b).", ":material/assignment_late:"), ("3 suspensiones en el año o falta muy grave -> Habilita Separación Definitiva por Dirección con comunicación a familia/UGEL (Num. 8.3.2.c) y Reconsideración (3 días presentar / 5 días resolver - Num. 9.2).", ":material/policy:")]: st.info(reg, icon=ic)
        st.warning("Numeral 10.4: Prohibido impedir el ingreso físico por tardanzas, inasistencias o presentación personal (solo retener para registro/orientación sin negar alimentación, baño o descanso).", icon=":material/shield:")
def obtener_opciones_por_rol(usuario):
    return {"Admin": ["Puerta", "Incidencias TOE", "Bloqueados", "Panel Direccion", "Reportes", "Alumnos", "Carnets", "Ventanas", "Justificaciones y Permisos", "Mantenimiento Datos", "Mi cuenta"], "Direccion": ["Panel Direccion", "Incidencias TOE", "Bloqueados", "Reportes", "Alumnos", "Carnets", "Ventanas", "Justificaciones y Permisos", "Mi cuenta"], "Auxiliar": ["Puerta", "Incidencias TOE", "Bloqueados", "Justificaciones y Permisos", "Reportes", "Mi cuenta"]}.get(usuario["rol"], ["Mi cuenta"])
RUTAS = {"Puerta": vista_puerta, "Incidencias TOE": vista_incidencias, "Bloqueados": vista_bloqueados, "Panel Direccion": vista_panel_direccion, "Reportes": vista_reportes, "Alumnos": vista_alumnos, "Carnets": vista_carnets, "Ventanas": vista_ventanas, "Mi cuenta": vista_mi_cuenta, "Justificaciones y Permisos": vista_justificaciones_permisos, "Mantenimiento Datos": vista_mantenimiento_datos}
_ICONOS_RUTA = {"Puerta": ":material/qr_code_scanner:", "Incidencias TOE": ":material/gavel:", "Bloqueados": ":material/block:", "Panel Direccion": ":material/monitoring:", "Reportes": ":material/assessment:", "Alumnos": ":material/school:", "Carnets": ":material/badge:", "Ventanas": ":material/schedule:", "Justificaciones y Permisos": ":material/event_available:", "Mantenimiento Datos": ":material/build:", "Mi cuenta": ":material/account_circle:"}
def vista_inicio(usuario):
    _hud(f"Bienvenido, {usuario['nombres']}", "Terminal de Control Escolar · Selecciona un módulo operativo", icon="rocket_launch", badge=usuario["rol"].upper())
    ops = [op for op in obtener_opciones_por_rol(usuario) if op not in ("Inicio", "Mi cuenta")]
    cols = st.columns(min(len(ops), 3))
    for i, op in enumerate(ops):
        if cols[i % 3].button(op, key=f"btn_inicio_{op}", use_container_width=True, icon=_ICONOS_RUTA.get(op, ":material/arrow_forward:")): st.session_state["menu"] = op; st.rerun()
def menu_lateral():
    usuario = st.session_state["user"]; rol, ops = usuario["rol"], obtener_opciones_por_rol(usuario)
    ini = _esc((usuario["nombres"] or "?")[0].upper())
    with st.sidebar:
        st.markdown(f'<div class="encabezado-sidebar">  <div class="nombre">{ini}. {_esc(usuario["nombres"])}</div>  <div class="rol">{_esc(rol)}</div></div>', unsafe_allow_html=True)
        if "menu" not in st.session_state or st.session_state["menu"] not in ops: st.session_state["menu"] = ops[0]
        op = st.radio("Menú", ops, key="menu", format_func=lambda x: f"{_ICONOS_RUTA.get(x, '')} {x}".strip(), label_visibility="collapsed"); st.divider()
        if st.button("Cerrar sesión", use_container_width=True, icon=":material/logout:"): cerrar_sesion(); st.rerun()
    return op
def _enrutar(op, usuario):
    v = RUTAS.get(op)
    if not v: st.warning("Vista no disponible.", icon=":material/warning:"); return
    if op not in obtener_opciones_por_rol(usuario): st.error("Sin permisos.", icon=":material/lock:"); auditar(usuario["usuario"], "Intento acceso no autorizado a " + op); return
    if op != "Reportes": st.session_state.pop("_rep_iniciado", None)
    if op != "Mantenimiento Datos": st.session_state.pop("_bk_unlock", None)
    if op != "Puerta": st.session_state.pop("_qr_sonido_pendiente", None); st.session_state.pop("_ultimo_modo", None)
    op_ant = st.session_state.get("_menu_anterior")
    if op_ant and op_ant != op:
        for k in ("perfil_alumno_id", "_perfil_ultimo_id", "carn_ver_seccion", "carn_grado_sel", "carn_sel_alumnos", "incidencia_ver_id", "_toe_scan_al_id", "_toe_cam_ultimo_res"): st.session_state.pop(k, None)
    st.session_state["_menu_anterior"] = op; v()
def _control_faltas():
    ult, t = st.session_state.get("_ultimo_control_faltas"), time.time()
    if ult and (t - ult) < 300: return
    st.session_state["_ultimo_control_faltas"] = t
    try: procesar_faltas_parciales()
    except Exception as e: log.warning(f"No se pudieron procesar faltas al cierre: {e}")
def _verificar_backup_por_tiempo():
    if time.time() - _S["r2_last"] < 1800: return
    with _S["r2_lock"]:
        if time.time() - _S["r2_last"] < 1800: return
        _S["r2_last"] = time.time()
    def _worker():
        try:
            from sync import _get_r2_client
            try: mtime_r2 = _get_r2_client().head_object(Bucket="asisyarina", Key="asistencia.db")["LastModified"].timestamp()
            except Exception: mtime_r2 = 0
            if time.time() - mtime_r2 > 14400: _backup_r2("automático 4h")
        except Exception as e: log.warning(f"Error verificando backup automático: {e}")
    threading.Thread(target=_worker, daemon=True).start()
@st.cache_data(ttl=300)
def _leer_css_estilos():
    css_p = Path(__file__).resolve().parent / "styles.css"
    if not css_p.exists(): return None
    with open(css_p, "r", encoding="utf-8") as f: return f.read()
def aplicar_estilos():
    try:
        css = _leer_css_estilos()
        if css: st.markdown(f"<style>{css}</style>", unsafe_allow_html=True)
        else: log.warning("styles.css no encontrado, usando estilos por defecto")
    except Exception as e: log.error(f"No se pudo cargar styles.css: {e}")
def _ruta_escudo():
    base_dir = Path(__file__).resolve().parent
    for p in (base_dir / "escudo.png", base_dir / "assets" / "escudo.png", base_dir / "static" / "escudo.png", Path("escudo.png")):
        if p.exists(): return p
    return None
def _parchar_streamlit_static(static_dir, esc_mtime=0.0):
    try:
        st_file = getattr(st, "__file__", None)
        if not st_file: return False
        st_static = Path(st_file).resolve().parent / "static"
        idx_p = st_static / "index.html"
        if not st_static.exists() or not idx_p.exists() or not os.access(st_static, os.W_OK): return False
        fav_p, fav_bak = st_static / "favicon.png", st_static / "favicon.streamlit.bak.png"
        if fav_p.exists() and not fav_bak.exists():
            try: fav_bak.write_bytes(fav_p.read_bytes())
            except Exception: pass
        archivos = [
            ("icon-192.png", "favicon.png"),
            ("apple-touch-icon.png", "toece-apple-touch-icon.png"),
            ("icon-192.png", "toece-icon-192.png"),
            ("icon-512.png", "toece-icon-512.png"),
            ("icon-maskable-512.png", "toece-icon-maskable-512.png"),
        ]
        for src_n, dst_n in archivos:
            src_p, dst_p = static_dir / src_n, st_static / dst_n
            if src_p.exists():
                raw = src_p.read_bytes()
                if not dst_p.exists() or dst_p.stat().st_mtime < esc_mtime or dst_p.read_bytes() != raw:
                    dst_p.write_bytes(raw)
        man_st = {
            "id": "/",
            "name": "Toeceyarina - I.E. Yarinacocha",
            "short_name": "Toeceyarina",
            "description": "Control de Asistencia y Tutoría TOE - I.E. Yarinacocha",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "orientation": "portrait",
            "theme_color": "#E65100",
            "background_color": "#0F172A",
            "icons": [
                {"src": "/toece-icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": "/toece-icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": "/toece-icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            ],
        }
        man_p, man_txt = st_static / "toece-manifest.json", json.dumps(man_st, ensure_ascii=False, indent=2)
        if not man_p.exists() or man_p.read_text(encoding="utf-8") != man_txt:
            man_p.write_text(man_txt, encoding="utf-8")
        if os.access(idx_p, os.W_OK):
            html_orig = idx_p.read_text(encoding="utf-8")
            idx_bak = st_static / "index.streamlit.bak.html"
            if not idx_bak.exists():
                try: idx_bak.write_text(html_orig, encoding="utf-8")
                except Exception: pass
            html_new = re.sub(r"<title>.*?</title>", "<title>Toeceyarina - I.E. Yarinacocha</title>", html_orig, count=1, flags=re.S)
            html_new = html_new.replace('href="./favicon.png"', 'href="./toece-icon-192.png"')
            html_new = re.sub(r"<!-- toece-pwa -->.*?<!-- /toece-pwa -->", "", html_new, flags=re.S)
            pwa_head = (
                '<!-- toece-pwa -->'
                '<link rel="manifest" href="./toece-manifest.json" data-ty-pwa="1" />'
                '<link rel="apple-touch-icon" sizes="180x180" href="./toece-apple-touch-icon.png" data-ty-pwa="1" />'
                '<link rel="icon" type="image/png" sizes="192x192" href="./toece-icon-192.png" data-ty-pwa="1" />'
                '<meta name="theme-color" content="#E65100" />'
                '<meta name="mobile-web-app-capable" content="yes" />'
                '<meta name="apple-mobile-web-app-capable" content="yes" />'
                '<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />'
                '<meta name="apple-mobile-web-app-title" content="Toeceyarina" />'
                '<!-- /toece-pwa -->'
            )
            if "</head>" in html_new:
                html_new = html_new.replace("</head>", pwa_head + "</head>", 1)
            if html_new != html_orig:
                idx_p.write_text(html_new, encoding="utf-8")
        return True
    except Exception as e:
        log.warning(f"No se pudo parchar static nativo de Streamlit: {e}")
        return False
@st.cache_resource
def _preparar_pwa_toeceyarina(mtime_key=0.0):
    esc_p = _ruta_escudo()
    if not esc_p: return None
    try:
        from PIL import Image, ImageOps
        base_dir = Path(__file__).resolve().parent
        static_dir = base_dir / "static"
        static_dir.mkdir(exist_ok=True)
        with Image.open(esc_p) as im:
            src = im.convert("RGBA")
            def _render_icon(size, pad_pct, bg=(255, 255, 255, 255)):
                canvas = Image.new("RGBA", (size, size), bg)
                inner = max(16, int(size * (1.0 - 2.0 * pad_pct)))
                fg = ImageOps.contain(src, (inner, inner), Image.LANCZOS)
                canvas.paste(fg, ((size - fg.width) // 2, (size - fg.height) // 2), fg)
                return canvas
            specs = [
                ("apple-touch-icon.png", 180, 0.10),
                ("icon-192.png", 192, 0.06),
                ("icon-512.png", 512, 0.06),
                ("icon-maskable-512.png", 512, 0.16),
            ]
            b64_map = {}
            for fname, sz, pad in specs:
                out_p = static_dir / fname
                if not out_p.exists() or out_p.stat().st_mtime < mtime_key:
                    _render_icon(sz, pad).save(out_p, format="PNG", optimize=True)
                if fname in ("apple-touch-icon.png", "icon-192.png"):
                    b64_map[fname] = "data:image/png;base64," + base64.b64encode(out_p.read_bytes()).decode("ascii")
        manifest_obj = {
            "id": "/",
            "name": "Toeceyarina - I.E. Yarinacocha",
            "short_name": "Toeceyarina",
            "description": "Control de Asistencia y Tutoría TOE - I.E. Yarinacocha",
            "start_url": "/",
            "scope": "/",
            "display": "standalone",
            "orientation": "portrait",
            "theme_color": "#E65100",
            "background_color": "#0F172A",
            "icons": [
                {"src": "/app/static/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": "/app/static/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": "/app/static/icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            ],
        }
        man_p = static_dir / "manifest.json"
        man_txt = json.dumps(manifest_obj, ensure_ascii=False, indent=2)
        if not man_p.exists() or man_p.read_text(encoding="utf-8") != man_txt:
            man_p.write_text(man_txt, encoding="utf-8")
        st_patched = _parchar_streamlit_static(static_dir, mtime_key)
        man_fb = dict(manifest_obj)
        man_fb["icons"] = [{"src": b64_map["icon-192.png"], "sizes": "192x192", "type": "image/png", "purpose": "any"}]
        man_fb_uri = "data:application/manifest+json;base64," + base64.b64encode(json.dumps(man_fb, ensure_ascii=False).encode("utf-8")).decode("ascii")
        return {"apple": b64_map["apple-touch-icon.png"], "icon192": b64_map["icon-192.png"], "manifest_fallback": man_fb_uri, "st_patched": st_patched}
    except Exception as e:
        log.warning(f"No se pudo preparar iconos PWA desde escudo.png: {e}")
        return None
def _inyectar_meta_pwa():
    if st.session_state.get("_pwa_meta_ok"): return
    esc_p = _ruta_escudo()
    if not esc_p: return
    info = _preparar_pwa_toeceyarina(esc_p.stat().st_mtime)
    if not info: return
    st.session_state["_pwa_meta_ok"] = True
    aj, ij, mj = json.dumps(info["apple"]), json.dumps(info["icon192"]), json.dumps(info["manifest_fallback"])
    st.components.v1.html(f"""<script>(function(){{try{{
var appleHref={aj},iconHref={ij},manFb={mj};
var wins=[];
try{{if(window.parent&&window.parent.document)wins.push(window.parent);}}catch(e){{}}
try{{if(window.top&&window.top.document&&wins.indexOf(window.top)===-1)wins.push(window.top);}}catch(e){{}}
if(!wins.length)wins=[window];
function patchWin(p){{
  var d=p.document,h=d&&(d.head||d.getElementsByTagName('head')[0]);
  if(!h)return;
  function upLink(rel,attrs){{
    var q=h.querySelectorAll('link[rel="'+rel+'"][data-ty-pwa="1"]');
    var el=q.length?q[0]:d.createElement('link');
    el.setAttribute('rel',rel);el.setAttribute('data-ty-pwa','1');
    Object.keys(attrs).forEach(function(k){{el.setAttribute(k,attrs[k]);}});
    if(!el.parentNode)h.appendChild(el);
  }}
  function upMeta(name,content){{
    var el=h.querySelector('meta[name="'+name+'"]');
    if(!el){{el=d.createElement('meta');el.setAttribute('name',name);h.appendChild(el);}}
    el.setAttribute('content',content);
  }}
  function stripCrowns(){{
    var ls=h.querySelectorAll('link[rel*="icon"],link[rel="apple-touch-icon"],link[rel="manifest"]');
    for(var i=0;i<ls.length;i++){{
      var l=ls[i];
      if(l.getAttribute('data-ty-pwa')==='1')continue;
      if(l.parentNode)l.parentNode.removeChild(l);
    }}
  }}
  stripCrowns();
  upLink('apple-touch-icon',{{sizes:'180x180',href:appleHref}});
  upLink('icon',{{type:'image/png',sizes:'192x192',href:iconHref}});
  upLink('shortcut icon',{{type:'image/png',href:iconHref}});
  upLink('manifest',{{href:manFb}});
  upMeta('theme-color','#E65100');
  upMeta('mobile-web-app-capable','yes');
  upMeta('apple-mobile-web-app-capable','yes');
  upMeta('apple-mobile-web-app-status-bar-style','black-translucent');
  upMeta('apple-mobile-web-app-title','Toeceyarina');
  if(!p.__tyPwaObs&&typeof MutationObserver!=='undefined'){{
    p.__tyPwaObs=new MutationObserver(function(){{stripCrowns();}});
    p.__tyPwaObs.observe(h,{{childList:true,subtree:true}});
  }}
  function tryStatic(idx){{
    var urls=['./toece-manifest.json','/toece-manifest.json','/app/static/manifest.json','./app/static/manifest.json'];
    if(idx>=urls.length)return;
    var url=urls[idx];
    fetch(url,{{method:'GET',cache:'no-store'}}).then(function(r){{
      if(!r||!r.ok)throw new Error('http');
      var ct=(r.headers.get('content-type')||'').toLowerCase();
      if(ct.indexOf('html')!==-1)throw new Error('html');
      return r.text();
    }}).then(function(txt){{
      var j=JSON.parse(txt);
      if(!j||!j.short_name)throw new Error('bad');
      var isRoot=url.indexOf('toece-manifest.json')!==-1;
      var base=url.replace(/\/?(toece-)?manifest\.json$/,'');
      var pfx=base?(base+'/'):(url.charAt(0)==='/'?'/':'./');
      upLink('manifest',{{href:url}});
      if(isRoot){{
        upLink('apple-touch-icon',{{sizes:'180x180',href:pfx+'toece-apple-touch-icon.png'}});
        upLink('icon',{{type:'image/png',sizes:'192x192',href:pfx+'toece-icon-192.png'}});
        upLink('shortcut icon',{{type:'image/png',href:pfx+'toece-icon-192.png'}});
      }}else{{
        upLink('apple-touch-icon',{{sizes:'180x180',href:pfx+'apple-touch-icon.png'}});
        upLink('icon',{{type:'image/png',sizes:'192x192',href:pfx+'icon-192.png'}});
        upLink('shortcut icon',{{type:'image/png',href:pfx+'icon-192.png'}});
      }}
    }}).catch(function(){{tryStatic(idx+1);}});
  }}
  tryStatic(0);
}}
for(var i=0;i<wins.length;i++){{try{{patchWin(wins[i]);}}catch(e){{}}}}
}}catch(e){{}}}})();</script>""", height=0)
def main():
    _esc_p = _ruta_escudo()
    st.set_page_config(page_title="Toeceyarina - I.E. Yarinacocha", page_icon=str(_esc_p) if _esc_p else ":material/school:", layout="wide", initial_sidebar_state="expanded")
    try:
        inicializar_bd(); aplicar_estilos(); _verificar_backup_por_tiempo()
        for qp in ("sesion", "ts"):
            if qp in st.query_params: del st.query_params[qp]
        if (cs := st.session_state.pop("_cookie_sync", None)): _emitir_cookie_js(*cs)
        if not _hay_usuarios(): st.session_state.pop("user", None); _vista_setup_inicial(); return
        if (u_val := _validar_cookie_sesion()): st.session_state["user"] = u_val
        else:
            if st.session_state.get("user"):
                for k in list(st.session_state.keys()): del st.session_state[k]
                _emitir_cookie_js("del", "", 0)
                st.warning("Sesión expirada o cerrada. Inicia sesión nuevamente.", icon=":material/schedule:")
            vista_login(); return
        if not _verificar_admin_activo(): st.error("No hay Admin activo en el sistema.", icon=":material/error:"); st.info("Contacta al desarrollador para restaurar el acceso.", icon=":material/info:"); st.stop()
        if st.session_state["user"].get("debe_cambiar_password"): vista_cambio_password_obligatorio(); return
        if modo_mantenimiento() and st.session_state["user"]["rol"] != "Admin": vista_mantenimiento(); return
        if sistema_bloqueado():
            _render_flash("_flash_aviso", banner=True)
            st.warning("El sistema no está configurado. No hay periodo activo con alumnos cargados.", icon=":material/warning:")
            if st.session_state["user"]["rol"] == "Admin": st.info("Ve a Mantenimiento Datos -> Auditoría y Periodos -> Periodos para crear un periodo y subir el Excel de alumnos.", icon=":material/info:"); st.session_state["menu"] = "Mantenimiento Datos"; _enrutar("Mantenimiento Datos", st.session_state["user"])
            else: st.info("Contacta al Administrador.", icon=":material/info:")
            return
        op = menu_lateral()
        _render_flash("_flash_aviso", banner=False)
        if op: _enrutar(op, st.session_state["user"])
    except Exception as e: st.error(f"Error inesperado: {e}", icon=":material/error:"); log.exception("Error en main")
    finally: _inyectar_meta_pwa()
if __name__ == "__main__": main()
