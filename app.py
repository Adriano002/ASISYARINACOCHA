# app.py - Sistema de Asistencia I.E. Yarinacocha
import hashlib, logging, re, secrets, threading, time
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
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
MAX_DIAS_PERMISO, HORAS_CIERRE_EVENTO, LIMITE_NUEVO, LIMITE_REINCIDENTE = 7, 2, 3, 1
def _cur_one(sql, p=()):
    with cursor() as (con, cur): cur.execute(sql, p); return cur.fetchone()
def _cur_all(sql, p=()):
    with cursor() as (con, cur): cur.execute(sql, p); return cur.fetchall()
def _ok_rerun(ok, msg):
    if ok: st.toast(msg); st.rerun()
    else: st.error(msg)
def _backup_r2(ctx):
    try:
        from sync import subir_bd; from db import DB_PATH
        subir_bd(DB_PATH); return True
    except Exception as e:
        log.error(f"Fallo backup {ctx}: {e}"); return False
def _get_sec(idsec): return _cur_one("SELECT s.id,s.nombre AS seccion,g.nombre AS grado,t.nombre AS turno FROM secciones s JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE s.id=?", (idsec,))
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
                log.info(f"Iniciando backup automático a las {h_str}...")
                try: subir_bd(DB_PATH); ultimo_backup_fecha = f"{f_str}_{h_str}"; log.info("Backup automático completado exitosamente.")
                except Exception as e: log.error(f"Fallo backup automático: {e}")
        except Exception as e: log.error(f"Error en el hilo de backup: {e}")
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
def confirmar_accion(clave, texto_boton="Confirmar", texto_check="¿Estás seguro de hacer esta acción?", tipo_boton="primary"):
    check = st.checkbox(texto_check, key=f"conf_{clave}"); return bool(st.button(texto_boton, type=tipo_boton, key=f"btn_conf_{clave}", disabled=not check))
def grado_a_ui(g): return "" if g is None else {"1": "1ro", "2": "2do", "3": "3ro", "4": "4to", "5": "5to"}.get(str(g).strip(), g)
def generar_qr(dni, size=220):
    import qrcode
    qr = qrcode.QRCode(version=1, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=10, border=2); qr.add_data(str(dni).strip()); qr.make(fit=True)
    return qr.make_image(fill_color="black", back_color="white").convert("RGB")
def generar_qr_bytes(dni, size=220): buf = BytesIO(); generar_qr(dni, size).save(buf, format="PNG"); buf.seek(0); return buf.getvalue()
def calcular_limite(es_reincidente): return LIMITE_REINCIDENTE if es_reincidente else LIMITE_NUEVO
def texto_ultima_oportunidad(): return "si llega tarde otra vez, mañana no podrá escanear."
def _columnas_responsive(n_items, max_cols=3): return st.columns(1)
def _botones_lista(items, etiqueta_fn, key_fn, max_cols=3):
    clickeado = None
    for item in items:
        if st.button(etiqueta_fn(item), width='stretch', key=key_fn(item)): clickeado = item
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
    try: return st.context.headers.get("X-Forwarded-For", "local")
    except Exception: return "local"
def auditar(usuario, accion, va=None, vn=None, tb=None, rid=None):
    try: escribir("INSERT INTO auditoria(usuario,accion,fecha,valor_anterior,valor_nuevo,tabla_afectada,registro_id,ip) VALUES(?,?,?,?,?,?,?,?)", (usuario, accion, timestamp_str(), va, vn, tb, rid, _ip()))
    except Exception as e: log.warning("audit: %s", e)
def cerrar_sesion():
    u = st.session_state.get("user")
    if u: auditar(u["usuario"], "Logout")
    st.query_params.clear()
    for k in list(st.session_state.keys()): del st.session_state[k]
def _bloqueado(u):
    if not u.get("bloqueado_hasta"): return False
    try: bh = datetime.strptime(u["bloqueado_hasta"], "%Y-%m-%d %H:%M:%S") if isinstance(u["bloqueado_hasta"], str) else u["bloqueado_hasta"]; return ahora() < bh
    except (ValueError, TypeError): return False
def autenticar(nombre_usuario, password):
    nombre_usuario = (nombre_usuario or "").strip().lower()
    with cursor() as (con, cur):
        cur.execute("SELECT * FROM usuarios WHERE LOWER(usuario)=? AND activo=1", (nombre_usuario,)); f = cur.fetchone()
        if not f: return None, "Usuario no encontrado o inactivo"
        u = dict(f); u["bloqueado_hasta"] = fmt_ts(u.get("bloqueado_hasta"))
        if _bloqueado(u):
            lim = datetime.strptime(u["bloqueado_hasta"], "%Y-%m-%d %H:%M:%S")
            return None, f"Cuenta bloqueada. Intenta en {int((lim - ahora().replace(tzinfo=None)).total_seconds() / 60) + 1} min"
        if not verificar_password(password, u["password"]):
            if u["rol"] == "Admin": auditar(nombre_usuario, "Intento fallido de login (Admin)"); return None, "Credenciales incorrectas."
            it = (u.get("intentos_fallidos") or 0) + 1
            if it >= MAX_INTENTOS: cur.execute("UPDATE usuarios SET intentos_fallidos=0,bloqueado_hasta=? WHERE id=?", (to_ts(ahora() + timedelta(minutes=MIN_BLOQUEO)), u["id"])); return None, f"Cuenta bloqueada por {MIN_BLOQUEO} min"
            cur.execute("UPDATE usuarios SET intentos_fallidos=? WHERE id=?", (it, u["id"])); return None, f"Credenciales incorrectas. Quedan {MAX_INTENTOS-it} intento(s)"
        cur.execute("UPDATE usuarios SET intentos_fallidos=0,bloqueado_hasta=NULL,ultimo_login=?,ultimo_ip=? WHERE id=?", (timestamp_str(), _ip(), u["id"]))
        u["ultimo_login"] = timestamp_str(); return u, ""
def _verificar_admin_activo(): return _cur_one("SELECT id FROM usuarios WHERE rol='Admin' AND activo=1") is not None
@st.cache_resource
def inicializar_bd():
    from sync import descargar_bd_si_no_existe; from db import DB_PATH; from pathlib import Path
    if not Path(DB_PATH).exists(): log.info("Descargando BD de R2 por primera vez (Caché Global)..."); descargar_bd_si_no_existe(str(DB_PATH))
    aplicar_schema(); _seed(); log.info("✅ Base de datos inicializada y lista para todos los usuarios."); return True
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
        if cur.fetchone()["n"] == 0: pwd = secrets.token_urlsafe(9); cur.execute("INSERT INTO usuarios(usuario,password,rol,nombres,debe_cambiar_password,es_principal) VALUES(? ,?,'Admin','Administrador',1,1)", ("admin", hashear_password(pwd))); log.warning("admin creado, pass temporal: %s", pwd)
def modo_mantenimiento(): f = _cur_one("SELECT valor FROM config WHERE clave=?", ("mantenimiento",)); return bool(f and f["valor"] == "1")
def activar_mantenimiento(usuario, mensaje=""):
    q = "INSERT INTO config(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor"
    escribir(q, ("mantenimiento", "1")); escribir(q, ("mantenimiento_msg", mensaje or "")); auditar(usuario["usuario"], "Activo modo mantenimiento")
def desactivar_mantenimiento(usuario): escribir("INSERT INTO config(clave,valor) VALUES(?,?) ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor", ("mantenimiento", "0")); auditar(usuario["usuario"], "Desactivo modo mantenimiento")
def mensaje_mantenimiento(): f = _cur_one("SELECT valor FROM config WHERE clave=?", ("mantenimiento_msg",)); return f["valor"] if f else ""
def vista_mantenimiento():
    st.title("Sistema en mantenimiento"); msg = mensaje_mantenimiento()
    if msg: st.warning(msg)
    st.info("Vuelve a intentarlo mas tarde.")
def obtener_periodo_activo():
    f = _cur_one("SELECT * FROM periodos WHERE activo=1 LIMIT 1")
    if not f: return None
    d = dict(f); d["fecha_inicio"], d["fecha_fin"], d["fecha_cierre"] = fmt_date(d.get("fecha_inicio")), fmt_date(d.get("fecha_fin")), fmt_ts(d.get("fecha_cierre")); return d
def periodo_tiene_alumnos(pid): return (_cur_one("SELECT COUNT(*) AS n FROM alumnos WHERE periodo_id=? AND activo=1", (pid,))["n"] or 0) > 0
def sistema_bloqueado(): p = obtener_periodo_activo(); return not p or not periodo_tiene_alumnos(p["id"])
def listar_periodos(): return leer_df("SELECT id,nombre,fecha_inicio,fecha_fin,activo,cerrado FROM periodos ORDER BY id DESC")
def listar_periodos_cerrados(): return leer_df("SELECT id,nombre,fecha_inicio,fecha_fin,fecha_cierre FROM periodos WHERE cerrado=1 ORDER BY id DESC")
def activar_periodo(idp, usuario):
    with cursor() as (con, cur):
        cur.execute("SELECT cerrado FROM periodos WHERE id=?", (idp,)); f = cur.fetchone()
        if not f: return False, "Periodo no encontrado."
        if f["cerrado"]: return False, "Ese periodo esta cerrado."
        cur.execute("UPDATE periodos SET activo=0"); cur.execute("UPDATE periodos SET activo=1 WHERE id=?", (idp,))
    auditar(usuario["usuario"], f"Activo periodo id={idp}", tb="periodos", rid=idp); _backup_r2("tras activar periodo"); return True, "Periodo activado."
def info_periodo_con_alumnos(): return leer_df("SELECT p.id,p.nombre,p.fecha_inicio,p.fecha_fin,p.activo,p.cerrado,(SELECT COUNT(*) FROM alumnos a WHERE a.periodo_id=p.id AND a.activo=1) AS alumnos_activos,(SELECT COUNT(*) FROM alumnos a WHERE a.periodo_id=p.id) AS alumnos_total FROM periodos p ORDER BY p.id DESC")
@st.cache_data(ttl=60)
def listar_turnos(): return [{**dict(f), "hora_entrada": fmt_time(f["hora_entrada"]), "hora_salida": fmt_time(f["hora_salida"])} for f in _cur_all("SELECT * FROM turnos ORDER BY id")]
def listar_ventanas(id_turno=None):
    filas = _cur_all("SELECT * FROM ventanas WHERE turno_id=? AND activo=1 ORDER BY orden,id", (id_turno,)) if id_turno else _cur_all("SELECT * FROM ventanas WHERE activo=1 ORDER BY turno_id,orden")
    return [{**dict(f), "hora_apertura": fmt_time(f["hora_apertura"]), "hora_limite_puntual": fmt_time(f["hora_limite_puntual"]), "hora_cierre": fmt_time(f["hora_cierre"])} for f in filas]
def _dia_dict(f): d = dict(f); d["fecha"], d["hora_entrada"] = fmt_date(d.get("fecha")), fmt_time(d.get("hora_entrada")); return d
def dia_especial_hoy(id_turno, fecha, id_seccion=None):
    f_str = fmt_date(fecha)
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
def secciones_por_turno(idt): return [dict(f) for f in _cur_all("SELECT s.*,g.nombre AS grado FROM secciones s JOIN grados g ON s.grado_id=g.id WHERE s.turno_id=? ORDER BY g.nombre,s.nombre", (idt,))]
def alumnos_de_seccion(idsec): return leer_df("SELECT a.id,a.dni,a.nombres,a.apellido_paterno,a.apellido_materno,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS nombre_completo FROM alumnos a WHERE a.seccion_id=? AND a.activo=1 ORDER BY a.apellido_paterno,a.apellido_materno,a.nombres", (idsec,))
def buscar_alumnos(texto, idg=None, idsec=None, limite=200):
    q, p = "SELECT a.id,a.dni,a.nombres,a.apellido_paterno,a.apellido_materno,g.id AS grado_id,g.nombre AS grado,s.id AS seccion_id,s.nombre AS seccion,t.nombre AS turno,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS nombre_completo FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE a.activo=1", []
    if texto:
        for w in [x.strip() for x in texto.split() if x.strip()]: q += " AND (a.nombres LIKE ? OR a.apellido_paterno LIKE ? OR a.apellido_materno LIKE ?)"; pat = f"%{w}%"; p += [pat, pat, pat]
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
        auditar(usuario["usuario"], "Creo alumno DNI " + dni, tb="alumnos"); return True, "Alumno " + nombres + " creado."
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
    auditar(usuario["usuario"], f"Movio alumno DNI {dni} de {old_txt} a {new_txt}" if old_txt != new_txt else f"Edito alumno DNI {dni}", tb="alumnos", rid=idal); return True, "Alumno editado."
def retirar_alumno(idal, dni, usuario): escribir("UPDATE alumnos SET activo=0,retirado_en=? WHERE id=?", (timestamp_str(), idal)); auditar(usuario["usuario"], "Desactivo alumno DNI " + dni, tb="alumnos", rid=idal); return True, "Alumno desactivado."
def reactivar_alumno(idal, dni, usuario): escribir("UPDATE alumnos SET activo=1,retirado_en=NULL WHERE id=?", (idal,)); auditar(usuario["usuario"], "Reactivo alumno DNI " + dni, tb="alumnos", rid=idal); return True, "Alumno reactivado."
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
    log.info("Import: %d nuevos, %d actualizados, %d errs", ins, reac, len(errs)); return ins, reac, errs
def _fecha_ultimo_desbloqueo(idal): f = _cur_one("SELECT fecha_fin FROM bloqueos WHERE alumno_id=? AND activo=0 AND fecha_fin IS NOT NULL ORDER BY fecha_fin DESC LIMIT 1", (idal,)); return f["fecha_fin"] if f else None
def _es_reincidente(idal): return _fecha_ultimo_desbloqueo(idal) is not None
def contar_tardanzas_desde_ultimo_desbloqueo(idal):
    desde = _fecha_ultimo_desbloqueo(idal)
    r = _cur_one("SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0 AND periodo_id=(SELECT id FROM periodos WHERE activo=1 LIMIT 1)", (idal,)) if desde is None else _cur_one("SELECT COUNT(*) AS n FROM tardanzas WHERE alumno_id=? AND justificada=0 AND fecha > ?", (idal, desde.date() if hasattr(desde, "date") else desde))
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
def vista_mantenimiento_datos():
    st.title("Mantenimiento y Contingencia"); usuario, tabs = st.session_state["user"], st.tabs(["Registro Manual (Pasado)", "Limpiar Base de Datos (R2)"])
    with tabs[0]:
        st.subheader("Registrar Asistencia de Días Anteriores"); st.info("Usa esta opción si hubo caída de internet o luz y se tomó asistencia en papel.")
        fecha_str = st.date_input("Selecciona la fecha a registrar", max_value=hoy_date(), key="fecha_pasado").strftime("%Y-%m-%d")
        st.markdown("---"); st.markdown("**Selecciona el grado y la sección**"); clave = "mant_sel"; idsec = _selector_grado_seccion(clave, "Elige el grado")
        if idsec:
            sec = _get_sec(idsec)
            if sec:
                if st.button("← Regresar a grados", key="mant_volver_grados"): st.session_state.pop(clave + "_idsec", None); st.rerun()
                st.markdown(f"### {sec['grado']} {sec['seccion']} - Turno {sec['turno']}"); df = alumnos_de_seccion(idsec)
                if not df.empty:
                    st.caption(f"{len(df)} alumnos. Marca el estado para la fecha **{fecha_str}**.")
                    for _, al in df.iterrows():
                        with st.container(border=True):
                            cols = st.columns([4, 1, 1, 1]); cols[0].write(f"**{al['nombre_completo']}**")
                            for col, est, lbl, pref, kw in [(cols[1], PUNTUAL, "Puntual", "punt", {"type": "primary"}), (cols[2], TARDANZA, "Tardanza", "tard", {}), (cols[3], FALTA, "Falta", "falt", {})]:
                                if col.button(lbl, key=f"{pref}_{al['id']}", width='stretch', **kw): _ok_rerun(*registrar_asistencia_manual_pasada(al["dni"], fecha_str, est, usuario, f"Registro tardío ({lbl})"))
    with tabs[1]:
        st.subheader("Limpieza de Asistencias Antiguas"); st.warning("Esta acción eliminará PERMANENTEMENTE las asistencias antiguas de la base de datos para reducir el peso del archivo que se sube a R2.")
        with st.container(border=True):
            meses = st.slider("Mantener asistencias de los últimos (meses):", min_value=3, max_value=12, value=6, key="slider_meses")
            st.write(f"Se borrarán todos los registros anteriores a **{meses} meses**.")
            check = st.checkbox("Entiendo que esta acción borra datos y no se puede deshacer.", key="check_limpiar")
            if st.button("Eliminar y Compactar Base de Datos", type="primary", use_container_width=True, disabled=not check, key="btn_limpiar_bd"):
                with st.spinner("Compactando base de datos... Esto puede tardar unos segundos."):
                    try:
                        ba, bt, fl = limpiar_asistencias_antiguas(meses_a_mantener=meses)
                        if ba == 0 and bt == 0: st.info("No hay registros tan antiguos para borrar.")
                        else: st.success(f"¡Limpieza exitosa! Se eliminaron {ba} asistencias y {bt} tardanzas anteriores al {fl}."); st.info("El archivo local ahora pesa menos. Ve a la vista de 'Backup' y presiona 'Subir a R2' para actualizar la nube.")
                    except Exception as e: st.error(f"Error al limpiar: {e}")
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
def registrar_entrada(dni, usuario, origen="qr"):
    dni = (dni or "").strip()
    if not re.fullmatch(r"\d{8}", dni): return False, "ERROR", "DNI invalido", {}
    al = _buscar_alumno_por_dni(dni)
    if not al: return False, "ERROR", "DNI no encontrado", {}
    bloq = alumno_bloqueado(al["id"])
    if bloq: auditar(usuario["usuario"], "Intento escaneo bloqueado DNI " + dni, tb="bloqueos", rid=al["id"]); return False, "BLOQUEADO", _nombre_completo(al) + " | BLOQUEADO - retener y llevar a Direccion", {"alumno": al, "motivo": bloq["motivo"]}
    if al["turno"] == "Mañana" and datetime.strptime(hora_corta(), "%H:%M").time() >= datetime.strptime("08:00", "%H:%M").time():
        if st.session_state.get("_psico_preguntar") and st.session_state.get("_psico_dni") == dni:
            st.session_state["_psico_preguntar"], st.session_state["_psico_dni"] = False, None
            estado_forzado = "Puntual" if st.session_state.get("_psico_afirmativo") else None; st.session_state["_psico_afirmativo"] = False
        else: st.session_state["_psico_preguntar"], st.session_state["_psico_dni"], st.session_state["_psico_timestamp"] = True, dni, time.time(); return False, "PREGUNTA_PSICO", "", {"alumno": al}
    else:
        estado_forzado = None
        for k in ("_psico_preguntar", "_psico_dni", "_psico_afirmativo"): st.session_state.pop(k, None)
    reincidente = _es_reincidente(al["id"]); limite = calcular_limite(reincidente); n_previas = contar_tardanzas_desde_ultimo_desbloqueo(al["id"])
    if n_previas >= limite:
        if not bloq: crear_bloqueo(al["id"], f"{n_previas} tardanza(s) acumulada(s) - reincidente={reincidente}", usuario, "automatico")
        auditar(usuario["usuario"], "Intento escaneo bloqueado DNI " + dni, tb="bloqueos", rid=al["id"])
        return False, "BLOQUEADO", _nombre_completo(al) + " | BLOQUEADO (alcanzó el limite de tardanzas) - retener", {"alumno": al, "motivo": "limite alcanzado"}
    fecha_str, fecha_d, ha, per = hoy_str(), hoy_date(), hora_corta(), obtener_periodo_activo(); pid = per["id"] if per else None
    if _cur_one("SELECT id FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='feriado' LIMIT 1", (fecha_d,)): return False, "ERROR", "Hoy es feriado, no se registra", {}
    v = ventana_activa_para_alumno(al["turno_id"], fecha_str, al["seccion_id"])
    if not v: return False, "ERROR", _nombre_completo(al) + f" | Fuera de horario ({ha}). Ventana cerrada.", {"alumno": al}
    permiso, tipo_real = hay_permiso_activo(al["id"], fecha_str), v["tipo"]
    if v.get("es_evento") and v["tipo"] == VENT_CLASES: tipo_real = VENT_CLASES if v.get("contar_como_clases") else TIPO_ASIST_EVENTO
    dia_id, ev_nombre = v.get("dia_especial_id"), v.get("evento_nombre")
    with cursor() as (con, cur):
        cur.execute("SELECT id,estado FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo=?", (al["id"], fecha_d, tipo_real)); ex = cur.fetchone()
        if ex: return False, "ERROR", _nombre_completo(al) + f" ya registro {tipo_real} hoy ({ex['estado']})", {}
        if v["tipo"] == VENT_REF:
            try:
                cur.execute("INSERT INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,origen,periodo_id,dia_especial_id) VALUES(?,?,?,'reforzamiento',?,?,?,?,?,?)", (al["id"], fecha_d, v["id"], ha, REF_ASISTIO, 1 if permiso else 0, origen, pid, dia_id))
                if al["turno"] == "Tarde":
                    cur.execute("SELECT id FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo='clases'", (al["id"], fecha_d))
                    if not cur.fetchone(): cur.execute("INSERT INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,origen,periodo_id,dia_especial_id) VALUES(?,?,NULL,'clases',?,'Puntual',?,?,?,?)", (al["id"], fecha_d, ha, 1 if permiso else 0, origen, pid, dia_id))
            except Exception as e:
                if "unique" in str(e).lower() or "duplicate" in str(e).lower(): return False, "ERROR", _nombre_completo(al) + " ya registro reforzamiento hoy", {}
                raise
            suf = " | Reforzamiento + Clases Puntual " if al["turno"] == "Tarde" else " | Asistio a reforzamiento "
            return True, "REFORZAMIENTO", _nombre_completo(al) + " | " + al["grado"] + " " + al["seccion"] + suf + ha, {"alumno": al, "evento_nombre": None}
        if al["turno"] == "Tarde":
            cur.execute("SELECT id,estado,hora FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo IN ('clases','evento')", (al["id"], fecha_d))
            if cur.fetchone(): return False, "ERROR", _nombre_completo(al) + " ya tiene registro hoy.", {}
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
        return True, "TARDANZA", msg, {"alumno": al, "numero": n, "accion": acc, "evento_nombre": ev_nombre, "alcanzo_limite": alcanzo_limite, "ultima_oportunidad": ultima_oport}
    return True, "PUNTUAL", _nombre_completo(al) + " | " + al["grado"] + " " + al["seccion"] + " | " + tipo_real.upper() + " Puntual " + ha, {"alumno": al, "evento_nombre": ev_nombre}
def procesar_faltas_parciales():
    from db import cursor; from datetime import datetime
    try:
        tm = [t for t in listar_turnos() if t["nombre"] == "Mañana"]
        if tm:
            vc = next((v for v in listar_ventanas(tm[0]["id"]) if v["tipo"] == "clases"), None)
            if vc and hora_corta() > vc["hora_cierre"]:
                for k in ("_psico_preguntar", "_psico_dni", "_psico_afirmativo"): st.session_state.pop(k, None)
    except Exception: pass
    fecha_d, fecha_str, h, per = hoy_date(), hoy_str(), hora_corta(), obtener_periodo_activo(); pid = per["id"] if per else None
    with cursor() as (con, cur):
        cur.execute("SELECT id FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='feriado' LIMIT 1", (fecha_d,))
        if cur.fetchone(): return
        for t in listar_turnos():
            for v in listar_ventanas(t["id"]):
                if h < v["hora_cierre"]: continue
                tipo = "clases" if v["tipo"] == VENT_CLASES else "reforzamiento"
                cur.execute("SELECT a.id FROM alumnos a JOIN secciones s ON a.seccion_id=s.id WHERE s.turno_id=? AND a.activo=1", (t["id"],))
                for al in cur.fetchall():
                    cur.execute("SELECT id FROM asistencias WHERE alumno_id=? AND fecha=? AND ventana_id=?", (al["id"], fecha_d, v["id"]))
                    if cur.fetchone(): continue
                    if hay_permiso_activo(al["id"], fecha_str): cur.execute("INSERT OR IGNORE INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,observacion,origen,periodo_id) VALUES(?,?,?,?,?,?,1,?,?,?)", (al["id"], fecha_d, v["id"], tipo, h, PERMISO, "Permiso vigente", "auto", pid)); continue
                    jp = _aplicar_just_prev(cur, al["id"], fecha_str, "Falta") if v["tipo"] == VENT_CLASES else False
                    cur.execute("INSERT OR IGNORE INTO asistencias(alumno_id,fecha,ventana_id,tipo,hora,estado,justificada,origen,periodo_id) VALUES(?,?,?,?,?,?,?,?,?)", (al["id"], fecha_d, v["id"], tipo, h, "Falta" if v["tipo"] == VENT_CLASES else "No asistio", 1 if jp else 0, "auto", pid))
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
def _procesar_escaneo(dni):
    u = st.session_state.get("user")
    if not u or st.session_state.get("_psico_preguntar"): return
    ok, tipo, msg, extra = registrar_entrada(dni, u, origen="qr")
    es_dup = (not ok and tipo == "ERROR" and ("ya registro" in msg or "ya tiene" in msg))
    sonido = "error" if tipo == "PREGUNTA_PSICO" else ("duplicado" if es_dup else ("error" if (not ok and tipo == "ERROR") else ("bloqueado" if tipo == "BLOQUEADO" else ("tardanza" if (ok and tipo == "TARDANZA") else ("puntual" if ok else "error")))))
    st.session_state.setdefault("_qr_mensajes", []); st.session_state["_qr_mensajes"].insert(0, {"dni": dni, "tipo": tipo, "mensaje": msg, "extra": extra, "ts": time.time()}); st.session_state["_qr_mensajes"] = st.session_state["_qr_mensajes"][:3]
    c = st.session_state.get("_qr_sonido_contador", 0) + 1; st.session_state["_qr_sonido_contador"] = c
    st.session_state["_qr_sonido_pendiente"] = {"kind": sonido, "nonce": c, "ts": time.time()}
    if time.time() - st.session_state.get("_psico_timestamp", 0) > 60:
        for k in ("_psico_preguntar", "_psico_dni", "_psico_afirmativo"): st.session_state.pop(k, None)
def escaner_qr_continuo(key="qr_scanner"):
    result = None if st.session_state.get("_qr_desbloqueo_exitoso") else qr_scanner(key=f"qr_{key}_{st.session_state.get('_qr_mount_id', 0)}", on_scan=lambda: None)
    if result is not None and getattr(result, "qr_dni", None):
        dni, ult = str(result.qr_dni).strip(), st.session_state.get("_ultimo_qr_scan", {})
        if not (ult.get("dni") == dni and (time.time() - ult.get("ts", 0)) < 5.0):
            st.session_state["_ultimo_qr_scan"] = {"dni": dni, "ts": time.time()}; _procesar_escaneo(dni)
            if st.session_state.get("_qr_mensajes", [{}])[0].get("tipo") == "BLOQUEADO": st.rerun()
            kind = (st.session_state.get("_qr_sonido_pendiente") or {}).get("kind", "")
            if kind: st.components.v1.html(f"<script>(function(){{try{{if(window.parent&&typeof window.parent.__qrFeedback==='function'){{window.parent.__qrFeedback('{kind}');}}}}catch(e){{}}}})();</script>", height=0); st.session_state.pop("_qr_sonido_pendiente", None)
    desbloq = st.session_state.get("_qr_desbloqueo_exitoso")
    if desbloq:
        st.success(f"**{desbloq['nombre']}** desbloqueado con éxito. **Vuelve a escanear su QR**.")
        if st.button("OK, entendido", key="ok_desbloq_msg", type="secondary", width='stretch'):
            st.session_state.pop("_qr_desbloqueo_exitoso", None); st.session_state["_qr_mount_id"] = st.session_state.get("_qr_mount_id", 0) + 1; st.rerun()
    mensajes = st.session_state.get("_qr_mensajes", [])[:3]; st.session_state["_qr_mensajes"] = mensajes
    if mensajes:
        if (time.time() - mensajes[0].get("ts", 0)) < 8: _render_mensaje_qr(mensajes[0])
        if len(mensajes) > 1:
            st.markdown('<div class="scan-ultimos">Últimos escaneos</div>', unsafe_allow_html=True)
            for m in mensajes[1:3]: _render_mensaje_qr(m)
    ult_scan = st.session_state.get("_ultimo_qr_scan", {})
    if ult_scan and (time.time() - ult_scan.get("ts", 0)) > 10: st.session_state.pop("_ultimo_qr_scan", None)
def _render_mensaje_qr(msg):
    tipo, mensaje, extra = msg["tipo"], msg["mensaje"], msg.get("extra") or {}
    alumno = extra.get("alumno") or {}; ev, dni = extra.get("evento_nombre"), alumno.get("dni")
    nom_al = (alumno.get("apellido_paterno", "") + " " + (alumno.get("apellido_materno") or "") + ", " + alumno.get("nombres", "")).strip(", ")
    if tipo == "PREGUNTA_PSICO":
        st.warning(f"El alumno **{nom_al}** está llegando después de las 8:00 AM."); st.info("¿Este alumno viene de cita psicológica?"); c1, c2 = st.columns(2)
        for col, lbl, val, kf, kw in [(c1, "Sí, es de psicología", True, f"psico_si_{dni}", {"type": "primary"}), (c2, "No, marcar tardanza", False, f"psico_no_{dni}", {})]:
            if col.button(lbl, width='stretch', key=kf, **kw):
                st.session_state["_ultimo_qr_scan"], st.session_state["_psico_afirmativo"], st.session_state["_psico_preguntar"] = {"dni": dni, "ts": time.time()}, val, False; _procesar_escaneo(dni); st.rerun()
        return
    clase = {"PUNTUAL": "qr-puntual", "TARDANZA": "qr-tardanza", "REFORZAMIENTO": "qr-refuerzo", "BLOQUEADO": "qr-bloqueado", "INFO": "qr-info", "ERROR": "qr-error"}.get(tipo, "qr-error")
    if tipo == "TARDANZA":
        if extra.get("accion") == ACC_DERIVADO: mensaje += " -> Derivar a Direccion"; clase = "qr-derivado"
        if extra.get("alcanzo_limite"): clase = "qr-retenido"
        elif extra.get("ultima_oportunidad"): clase = "qr-ultima"
    st.markdown(f'<div class="qr-msg {clase}">' + (f'<div class="qr-evento">Evento: {ev}</div>' if ev else '') + (f'<div class="qr-nombre">{nom_al}</div>' if alumno else '') + f'<div class="qr-texto">{mensaje}</div></div>', unsafe_allow_html=True)
    if tipo == "BLOQUEADO" and alumno and alumno.get("id"):
        aid = alumno["id"]; st.warning("¿Deseas desbloquear a este estudiante ahora?"); c1, c2 = st.columns(2)
        if c1.button("Si, desbloquear", key=f"desbloq_si_{aid}", type="primary", width='stretch'):
            liberar_bloqueo(aid, st.session_state["user"], "Desbloqueo inmediato desde escaneo QR")
            st.session_state["_qr_desbloqueo_exitoso"] = {"dni": dni, "nombre": nom_al}; st.session_state.pop("_qr_mensajes", None); st.rerun()
        if c2.button("No, dejarlo bloqueado", key=f"desbloq_no_{aid}", width='stretch'):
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
def _perfil_alumno(idal):
    d = perfil_alumno_datos(idal)
    if not d: st.warning("Alumno no encontrado."); st.session_state.pop("perfil_alumno_id", None); return
    al, usuario = d["alumno"], st.session_state["user"]
    if st.session_state.get("_perfil_ultimo_id") != idal:
        for k in ("_anular_perm_id", "_anular_jp_id", "justif_id"): st.session_state.pop(k, None)
    st.session_state["_perfil_ultimo_id"] = idal
    if st.button("← Volver a la lista", key="volver_perfil"): st.session_state.pop("perfil_alumno_id", None); st.session_state.pop("_perfil_ultimo_id", None); st.rerun()
    nombre, inicial = _nombre_completo(al), (al['apellido_paterno'] or al['nombres'] or "?")[0].upper()
    with st.container(border=True):
        c1, c2 = st.columns([1, 4]); c1.markdown(f"<h1 style='text-align: center; color: #E87B4A; font-size: 60px; margin: 0;'>{inicial}</h1>", unsafe_allow_html=True)
        with c2: st.subheader(nombre); st.write(f"**{al['grado']} {al['seccion']}** — Turno {al['turno']} — DNI {al['dni']}"); st.markdown(f"**Estado:** {'🔴 BLOQUEADO' if d['bloqueado'] else '🟢 ACTIVO'}")
    with st.container(border=True):
        st.markdown("**Datos del Apoderado**"); c1, c2 = st.columns(2); c1.write(f"**Apoderado:** {al['nombre_apoderado'] or '-'}"); c2.write(f"**Teléfono:** {al['telefono_apoderado'] or '-'}")
    with st.container(border=True):
        st.markdown("**Estadísticas del Periodo**")
        for vals in [[("Puntuales", d['total_puntuales']), ("Tardanzas", d['total_tardanzas']), ("Faltas", d['total_faltas']), ("Reforzamiento", d['total_ref_asistio']), ("Tard. Injust.", d['tard_injust'])], [("Tard. desde desbloqueo", d['n_ciclo']), ("Límite permitido", d['limite']), ("Reincidente", "SI" if d['reincidente'] else "NO"), ("Bloqueado", "SI" if d['bloqueado'] else "NO")]]:
            for col, (lbl, v) in zip(st.columns(len(vals)), vals): col.metric(lbl, v)
    c_izq, c_der = st.columns(2)
    with c_izq:
        with st.container(border=True):
            st.markdown("**Gestión de Bloqueo Manual**")
            if d["bloqueado"]:
                st.error("Este alumno está BLOQUEADO actualmente.")
                if st.button("Desbloquear Alumno Ahora", type="primary", width='stretch', key="btn_desbloq_manual"): liberar_bloqueo(al["id"], usuario, "Desbloqueado manualmente desde perfil"); st.toast("Alumno desbloqueado."); st.rerun()
            else:
                st.info("El alumno no está bloqueado."); motivo_m = st.text_input("Motivo del bloqueo manual (obligatorio)", key="motivo_bloq_manual", placeholder="Ej: Falta grave...")
                if st.button("Bloquear Alumno Ahora", type="primary", width='stretch', key="btn_bloq_manual"):
                    if not motivo_m.strip(): st.error("El motivo es obligatorio.")
                    else: crear_bloqueo(al["id"], f"BLOQUEO MANUAL: {motivo_m.strip()}", usuario, origen="manual"); st.toast(f"Alumno {al['nombres']} bloqueado manualmente."); st.rerun()
    with c_der:
        with st.container(border=True):
            st.markdown("**Acciones**"); pdf = pdf_carnet_alumno(al["dni"])
            if pdf: st.download_button("📄 Carnet QR", pdf, f"carnet_{al['dni']}.pdf", "application/pdf", width='stretch', key="acc_carnet")
            st.download_button("📊 Historial (Excel)", df_a_xlsx(d["asistencias"], "Historial"), f"historial_{al['dni']}.xlsx", width='stretch', key="acc_hist")
            pdf_res = pdf_resumen_alumno(al["id"])
            if pdf_res: st.download_button("📑 Resumen (PDF)", pdf_res, f"resumen_{al['dni']}.pdf", "application/pdf", width='stretch', key="acc_res")
            if usuario["rol"] == "Admin":
                if al.get("activo", 1) == 1:
                    if st.button("❌ Desactivar Alumno", width='stretch', key="acc_desac"): st.session_state["_desac_al"] = True
                elif st.button("Reactivar Alumno", width='stretch', key="acc_reac"): st.session_state["_reac_al"] = True
    for sk, tit, chk, fn in [("_desac_al", "Confirmar desactivacion", "¿Estas seguro de desactivar a este alumno?", retirar_alumno), ("_reac_al", "Confirmar reactivacion", "¿Estas seguro de reactivar a este alumno?", reactivar_alumno)]:
        if st.session_state.get(sk):
            with st.expander(tit, expanded=True):
                if confirmar_accion(sk[1:], "Confirmar", chk): _, msg = fn(al["id"], al["dni"], usuario); st.session_state.pop(sk, None); st.toast(msg); st.rerun()
    with st.expander("Código QR del Alumno"): st.columns([1, 1, 1])[1].image(generar_qr(al["dni"]), width=220)
    tabs = st.tabs(["Asistencias", "Tardanzas", "Bloqueos", "Permisos", "Justificaciones previas"])
    with tabs[0]:
        if d["asistencias"].empty: st.info("Sin asistencias.")
        else:
            for _, ast in d["asistencias"].head(50).iterrows():
                c1, c2, c3, c4 = st.columns([2, 3, 2, 1]); c1.write(f"**{ast['fecha']}**"); c2.write(str(ast['tipo']) + " - " + str(ast['estado']) + (" - " + str(ast['evento_nombre']) if ast['tipo'] == "evento" and ast.get("evento_nombre") else ""))
                if ast["estado"] == "Falta":
                    jf, jp = bool(ast["justificada"]) if not pd.isna(ast["justificada"]) else False, ast.get("justificado_por") or ""
                    c3.write(("Justificada" + (" por " + str(jp) if jp else "")) if jf else "Sin justificar")
                    if jf:
                        if c4.button("Quitar", key="quitar_" + str(ast['id'])): _ok_rerun(*quitar_justificacion(ast["id"], usuario))
                    else:
                        puede, _ = _puede_justificar(fmt_date(ast["fecha"]), tipo_asistencia=FALTA, ventana_id=ast.get("ventana_id"))
                        if puede:
                            if c4.button("Justificar", key="just_" + str(ast['id'])): st.session_state["justif_id"] = ast["id"]; st.rerun()
                        else: c4.caption("Cerrada")
                else: c3.write("-")
            if st.session_state.get("justif_id"):
                jid = st.session_state["justif_id"]; st.markdown("---"); st.markdown("Justificar falta"); obs = st.text_input("Observacion (obligatoria)", key="justif_obs"); cc1, cc2 = st.columns(2)
                if cc1.button("Confirmar", type="primary"):
                    if not obs.strip(): st.error("La observacion es obligatoria.")
                    else:
                        ok, msg = justificar_asistencia(jid, obs, usuario)
                        if ok: st.session_state.pop("justif_id", None)
                        _ok_rerun(ok, msg)
                if cc2.button("Cancelar"): st.session_state.pop("justif_id", None); st.rerun()
    with tabs[1]:
        if d["tardanzas"].empty: st.info("Sin tardanzas.")
        else: st.dataframe(d["tardanzas"], width='stretch', hide_index=True)
    with tabs[2]:
        if d["bloqueos"].empty: st.info("Sin bloqueos.")
        else: st.dataframe(d["bloqueos"], width='stretch', hide_index=True)
    with tabs[3]:
        if d["permisos"].empty: st.info("Sin permisos registrados para este alumno.")
        else:
            st.caption(f"{len(d['permisos'])} permiso(s) registrado(s). Solo se pueden anular los PENDIENTES (futuros).")
            for _, perm in d["permisos"].iterrows():
                c1, c2, c3 = st.columns([4, 2, 1]); activo = bool(perm["activo"]) if not pd.isna(perm["activo"]) else False
                aplicado = (_cur_one("SELECT COUNT(*) AS n FROM asistencias WHERE alumno_id=? AND fecha BETWEEN ? AND ? AND estado='Permiso'", (al["id"], to_date(perm['fecha_inicio']), to_date(perm['fecha_fin'])))["n"] or 0) > 0
                c1.write(f"**{perm['fecha_inicio']} → {perm['fecha_fin']}** — {perm['motivo']}"); c2.write("Anulado" if not activo else ("Aplicado" if aplicado else "Pendiente"))
                if activo and not aplicado and c3.button("Anular", key=f"anul_perm_{perm['id']}"): st.session_state["_anular_perm_id"] = int(perm["id"]); st.rerun()
            if st.session_state.get("_anular_perm_id"):
                pid = st.session_state["_anular_perm_id"]; st.markdown("---"); st.warning("Vas a anular este permiso (pendiente).")
                motivo_e = st.text_input("Motivo de anulacion (opcional)", key=f"anul_perm_motivo_{pid}")
                if confirmar_accion(f"anul_perm_{pid}", "Confirmar anulacion", "¿Estas seguro de anular este permiso?"):
                    ok, msg = eliminar_permiso(pid, usuario, motivo_e); st.session_state.pop("_anular_perm_id", None); _ok_rerun(ok, msg)
                if st.button("Cancelar", key=f"anul_perm_cancel_{pid}"): st.session_state.pop("_anular_perm_id", None); st.rerun()
    with tabs[4]:
        if d["justificaciones_previas"].empty: st.info("Sin justificaciones previas registradas para este alumno.")
        else:
            dj = d["justificaciones_previas"].copy()
            def _estado_jp(v):
                try: v = int(v)
                except (ValueError, TypeError): v = 0
                return "Aplicada" if v == 1 else ("Anulada" if v == -1 else "Pendiente")
            dj["estado_txt"] = dj["aplicada"].apply(_estado_jp); st.caption(f"{len(dj)} justificacion(es) previa(s). Solo se anulan las PENDIENTES.")
            for _, jp in dj.iterrows():
                c1, c2, c3, c4 = st.columns([3, 3, 2, 1]); c1.write(f"**{jp['fecha_objetivo']}**"); c2.write(jp["motivo"]); c3.write(jp["estado_txt"])
                try: ap = int(jp["aplicada"])
                except (ValueError, TypeError): ap = 0
                if ap == 0 and c4.button("Anular", key=f"anul_jp_{jp['id']}"): st.session_state["_anular_jp_id"] = int(jp["id"]); st.rerun()
                elif ap == -1 and c4.button("Reactivar", key=f"reac_jp_{jp['id']}"): st.session_state["_reactivar_jp_id"] = int(jp["id"]); st.rerun()
            for sk, tit_box, fn_box, btn_txt, chk_txt, inp_lbl, pref, is_warn in [("_anular_jp_id", "Vas a anular esta justificacion previa (pendiente).", anular_justificacion_previa, "Confirmar anulacion", "¿Estas seguro de anular esta justificacion?", "Motivo de anulacion (opcional)", "anul_jp", True), ("_reactivar_jp_id", "Vas a reactivar esta justificacion previa (quedara pendiente).", reactivar_justificacion_previa, "Confirmar reactivacion", "¿Estas seguro de reactivar esta justificacion?", "Motivo nuevo (opcional)", "reac_jp", False)]:
                if st.session_state.get(sk):
                    jid = st.session_state[sk]; st.markdown("---"); (st.warning if is_warn else st.info)(tit_box); mot = st.text_input(inp_lbl, key=f"{pref}_motivo_{jid}")
                    if confirmar_accion(f"{pref}_{jid}", btn_txt, chk_txt): ok, msg = fn_box(jid, usuario, mot); st.session_state.pop(sk, None); _ok_rerun(ok, msg)
                    if st.button("Cancelar", key=f"{pref}_cancel_{jid}"): st.session_state.pop(sk, None); st.rerun()
def metricas_dia_turno(fecha, id_turno):
    fd, q_ast = to_date(fecha), "SELECT COUNT(*) AS n FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id WHERE ast.fecha=? AND s.turno_id=? AND "
    queries = {"total": ("SELECT COUNT(*) AS n FROM alumnos a JOIN secciones s ON a.seccion_id=s.id WHERE a.activo=1 AND s.turno_id=?", (id_turno,)), "puntuales": (q_ast + "ast.tipo='clases' AND ast.estado='Puntual'", (fd, id_turno)), "tardanzas": (q_ast + "ast.tipo='clases' AND ast.estado='Tardanza'", (fd, id_turno)), "faltas": (q_ast + "ast.tipo='clases' AND ast.estado='Falta'", (fd, id_turno)), "permisos": (q_ast + "ast.estado='Permiso'", (fd, id_turno)), "ref_asistio": (q_ast + "ast.tipo='reforzamiento' AND ast.estado='Asistio'", (fd, id_turno)), "justificadas": (q_ast + "ast.justificada=1", (fd, id_turno)), "bloqueados": ("SELECT COUNT(DISTINCT b.alumno_id) AS n FROM bloqueos b JOIN alumnos a ON b.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id WHERE b.activo=1 AND s.turno_id=?", (id_turno,))}
    res = {}
    with cursor() as (con, cur):
        for k, (sql, params) in queries.items(): cur.execute(sql, params); res[k] = cur.fetchone()["n"]
    return res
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
    auditar(usuario["usuario"], f"Cerro periodo {p['nombre']}", tb="periodos", rid=pid); _backup_r2("tras cerrar año"); return True, f"Periodo '{p['nombre']}' cerrado. Nuevo: '{nuevo_nombre}'."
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
        el += [_cabecera_pdf(f"<b>{titulo_base}</b><br/><font size=11 color='#4A4A4A'>{nombre_hoja}</font>{sub_ts}", e_tit, pad=10), Spacer(1, 12), Paragraph(leyenda, e_txt), Spacer(1, 10)]
        es_faltas = (nombre_hoja == "ALUMNOS QUE FALTARON")
        for titulo_bloque, df in bloques:
            el.append(Paragraph(f"{titulo_bloque}", e_blq))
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
def _generar_fotocheck_pil(alumno, escudo_path=None):
    from PIL import Image, ImageDraw, ImageFont; from pathlib import Path as _P; import qrcode, datetime as _dt
    BASE_DIR, W, H = _P(__file__).resolve().parent, 817, 550
    NAR_O, NAR_C, NAR_F, FONDO, BLANCO, NEGRO, GRIS_L, GRIS_T = (184, 92, 56), (212, 132, 96), (184, 92, 56), (255, 240, 225), (255, 255, 255), (17, 17, 17), (90, 60, 30), (150, 150, 150)
    img = Image.new("RGB", (W, H), FONDO); draw = ImageDraw.Draw(img)
    for py in range(0, H, 22):
        for px in range(0, W, 22): draw.ellipse([px - 1, py - 1, px + 1, py + 1], fill=(235, 210, 180))
    if escudo_path and _P(escudo_path).exists():
        try: esc = Image.open(str(escudo_path)).convert("RGBA").resize((280, 280), Image.LANCZOS); esc.putalpha(esc.split()[3].point(lambda p: int(p * 0.15))); img.paste(esc, ((W - 280) // 2 + 100, (H - 280) // 2), esc)
        except Exception: pass
    FOTO_W, FOTO_H, FRANJA_W = 216, 280, 216
    for y in range(H): t = y / H; draw.line([(0, y), (FRANJA_W, y)], fill=tuple(int(NAR_O[i] + (NAR_C[i] - NAR_O[i]) * t) for i in range(3)))
    def _font(size, bold=False, italic=False):
        for n in (["arialbi.ttf"] if (bold and italic) else (["arialbd.ttf"] if bold else (["ariali.ttf"] if italic else ["arial.ttf"]))):
            try: return ImageFont.truetype(str(BASE_DIR / n), size)
            except Exception: pass
        try: return ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", size)
        except Exception: return ImageFont.load_default()
    f_col, f_foto, f_tit, f_fra, f_lbl = _font(18, True), _font(24, True), _font(32, True), _font(32, True), _font(26, True)
    esc_size = int(FRANJA_W * 0.75); esc_x, esc_y = (FRANJA_W - esc_size) // 2, max(8, (H - FOTO_H - (esc_size + 62)) // 2 + 6)
    if escudo_path and _P(escudo_path).exists():
        try: esc_f = Image.open(str(escudo_path)).convert("RGBA").resize((esc_size, esc_size), Image.LANCZOS); img.paste(esc_f, (esc_x, esc_y), esc_f)
        except Exception: pass
    y_txt = esc_y + esc_size + 6
    for lbl in ["INSTITUCION", "EDUCATIVA", "YARINACOCHA"]:
        try: bbox = draw.textbbox((0, 0), lbl, font=f_col); tw = bbox[2] - bbox[0]
        except Exception: tw = len(lbl) * 7
        draw.text(((FRANJA_W - tw) // 2, y_txt), lbl, fill=BLANCO, font=f_col); y_txt += 18
    foto_y = H - FOTO_H; draw.rectangle([0, foto_y, FOTO_W, H], fill=BLANCO); draw.rectangle([0, foto_y, FOTO_W - 1, H - 1], outline=NAR_F, width=1)
    try: bb = draw.textbbox((0, 0), "FOTO", font=f_foto); tw, th = bb[2] - bb[0], bb[3] - bb[1]
    except Exception: tw, th = 40, 12
    draw.text(((FOTO_W - tw) // 2, foto_y + (FOTO_H - th) // 2), "FOTO", fill=GRIS_T, font=f_foto)
    DER_X, tit_txt = FRANJA_W + 14, "FOTOCHECK DEL ESTUDIANTE"
    try: tw = draw.textbbox((0, 0), tit_txt, font=f_tit)[2] - draw.textbbox((0, 0), tit_txt, font=f_tit)[0]
    except Exception: tw = 280
    esp_d = W - DER_X; draw.text((DER_X + (esp_d - tw) // 2, 10), tit_txt, fill=NEGRO, font=f_tit)
    ap_p, ap_m, nombres, dni = (alumno.get('apellido_paterno') or "").upper(), (alumno.get('apellido_materno') or "").upper(), (alumno.get('nombres') or "").upper(), alumno["dni"]
    gval = grado_a_ui(alumno.get('grado')) if 'grado_a_ui' in globals() else alumno.get('grado')
    grado, seccion, turno = (gval or "").upper(), (alumno.get('seccion') or "").upper(), (alumno.get('turno') or "").upper()
    try: per = obtener_periodo_activo() if 'obtener_periodo_activo' in globals() else None; per_txt = per["nombre"] if per else str(_dt.datetime.now().year)
    except Exception: per_txt = str(_dt.datetime.now().year)
    QR_SIZE, qr_x = 215, W - 215 - 12; ancho_info = qr_x - DER_X - 12
    def _ajustar(texto, size_ini, max_w, bold):
        for s in range(size_ini, 10, -1):
            f = _font(s, bold=bold)
            try: ancho = draw.textlength(texto, font=f)
            except Exception: ancho = len(texto) * s * 0.55
            if ancho <= max_w: return f
        return _font(10, bold=bold)
    INFO_Y, alto_l, ap_full = 95, 60, ap_p + " " + ap_m; y2 = INFO_Y + alto_l
    draw.text((DER_X, INFO_Y), ap_full, fill=NEGRO, font=_ajustar(ap_full, 46, ancho_info, True)); draw.text((DER_X, y2), nombres, fill=NEGRO, font=_ajustar(nombres, 46, ancho_info, True))
    def _linea(y, label, valor, size=42):
        draw.text((DER_X, y), label, fill=GRIS_L, font=f_lbl)
        try: an = draw.textlength(label, font=f_lbl)
        except Exception: an = len(label) * 15
        draw.text((DER_X + int(an) + 10, y), valor, fill=NEGRO, font=_ajustar(valor, size, ancho_info - int(an) - 10, True))
    for k, (lb, val) in enumerate([("DNI:", dni), ("GRADO:", f'{grado} "{seccion}"'), ("TURNO:", turno), ("PERIODO:", per_txt)], 1): _linea(y2 + k * alto_l, lb, val)
    qr = qrcode.QRCode(version=1, box_size=10, border=1); qr.add_data(str(dni).strip()); qr.make(fit=True)
    img.paste(qr.make_image(fill_color="black", back_color="white").convert("RGB").resize((QR_SIZE, QR_SIZE), Image.LANCZOS), (qr_x, 65))
    frase = 'Ser del CNY, es ser mejor'
    try: fw = draw.textbbox((0, 0), frase, font=f_fra)[2] - draw.textbbox((0, 0), frase, font=f_fra)[0]
    except Exception: fw = 500
    draw.text((DER_X + esp_d // 2 - fw // 2, H - 55), frase, fill=NAR_F, font=f_fra); return img
def _render_carnets(filas, titulo=None):
    import tempfile, os, gc; from reportlab.lib.pagesizes import A4; from reportlab.lib.styles import getSampleStyleSheet; from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, PageBreak, Table, TableStyle, Image as RLImage
    tf = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf"); temp_path = tf.name; tf.close()
    m, MM = 5, 2.8346; ANCHO, ALTO = 85.0 * MM, 53.0 * MM; esc = Path("escudo.png")
    doc = SimpleDocTemplate(temp_path, pagesize=A4, rightMargin=m, leftMargin=m, topMargin=m, bottomMargin=m)
    def _fotocheck(al): ib = BytesIO(); _generar_fotocheck_pil(al, esc if esc.exists() else None).save(ib, format="PNG"); ib.seek(0); return RLImage(ib, width=ANCHO, height=ALTO)
    el = [Paragraph(f"<b>{titulo}</b>", getSampleStyleSheet()["Heading2"]), Spacer(1, 6)] if titulo else []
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
    doc.build(el)
    with open(temp_path, "rb") as f: pdf_bytes = f.read()
    try: os.remove(temp_path)
    except Exception: pass
    return pdf_bytes
def _filas_alumnos_por_seccion(idsec): return _sql_al_full("a.seccion_id=? AND a.activo=1", (idsec,), "ORDER BY a.apellido_paterno,a.apellido_materno")
def pdf_carnets_por_seccion(idsec): f = _filas_alumnos_por_seccion(idsec); return _render_carnets(f) if f else None
def pdf_carnets_seleccionados(ids, titulo=None): return None if not ids else (_render_carnets(f, titulo) if (f := _sql_al_full(f"a.id IN ({','.join(['?']*len(ids))}) AND a.activo=1", tuple(ids), "ORDER BY a.apellido_paterno,a.apellido_materno")) else None)
def pdf_carnets_todos(): f = _sql_al_full("a.activo=1", (), "ORDER BY t.nombre,g.nombre,s.nombre,a.apellido_paterno,a.apellido_materno"); return _render_carnets(f, "Carnets - Todos los salones") if f else None
def pdf_carnet_individual(dni):
    from reportlab.pdfgen import canvas as pdfcanvas; from reportlab.lib.pagesizes import mm; from reportlab.lib.utils import ImageReader
    filas = _sql_al_full("a.dni=? AND a.activo=1", (dni,))
    if not filas: return None
    ib = BytesIO(); _generar_fotocheck_pil(filas[0], Path("escudo.png") if Path("escudo.png").exists() else None).save(ib, format="PNG"); ib.seek(0)
    w, h, buf = 85 * mm, 53 * mm, BytesIO(); c = pdfcanvas.Canvas(buf, pagesize=(w, h)); c.drawImage(ImageReader(ib), 0, 0, width=w, height=h); c.save(); buf.seek(0); return buf.getvalue()
def pdf_carnet_alumno(dni):
    from reportlab.platypus import SimpleDocTemplate
    filas = _sql_al_full("a.dni=? AND a.activo=1", (dni,)); return _render_carnets(filas) if filas else None
def generar_pdf_tabla_ancha(df, titulo, subtitulo=None, fuente_chica=False):
    from reportlab.lib import colors; from reportlab.lib.pagesizes import A4; from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle; from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle; from reportlab.lib.units import cm
    buf = BytesIO(); doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=2*cm, leftMargin=2*cm, topMargin=2*cm, bottomMargin=2.5*cm); est = getSampleStyleSheet()
    e_tit, e_sub = ParagraphStyle('Titulo', parent=est['Heading1'], fontSize=16, textColor=colors.HexColor('#C4562A'), fontName='Helvetica-Bold'), ParagraphStyle('Sub', parent=est['Normal'], fontSize=10, textColor=colors.HexColor('#666666'))
    el = [_cabecera_pdf(f"<b>{titulo}</b>", e_tit)] + ([Paragraph(subtitulo, e_sub)] if subtitulo else []) + [Paragraph(f"Generado hasta: {ahora().strftime('%Y-%m-%d %H:%M:%S')}", e_sub), Spacer(1, 12)]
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
    n_aux = st.session_state.get("user", {}).get("nombres", "Sistema"); nombre = al['apellido_paterno'] + " " + (al['apellido_materno'] or "") + ", " + al['nombres']
    el = [_cabecera_pdf("<b>REPORTE INDIVIDUAL DE ASISTENCIA</b>", e_tit), Paragraph(f"Generado por: <b>{n_aux}</b> | {ahora().strftime('%Y-%m-%d %H:%M:%S')}", e_sub), Spacer(1, 15)]
    t_al = Table([[Paragraph("Alumno:", e_lbl), Paragraph(nombre, e_sub)], [Paragraph("DNI:", e_lbl), Paragraph(str(al['dni']), e_sub)], [Paragraph("Grado:", e_lbl), Paragraph(f"{al['grado']} {al['seccion']} - Turno {al['turno']}", e_sub)], [Paragraph("Apoderado:", e_lbl), Paragraph(f"{al.get('nombre_apoderado') or '-'} (Tel: {al.get('telefono_apoderado') or '-'})", e_sub)]], colWidths=[3*cm, 14*cm])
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
    for idsec in ids_secs:
        sec = _get_sec(idsec)
        if not sec: continue
        gs = f"{sec['grado']} {sec['seccion']}"
        for flag, dest in [(1, todos_just), (0, todos_injust)]:
            df_f = leer_df(f"SELECT a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno FROM alumnos a JOIN asistencias ast ON ast.alumno_id=a.id WHERE a.seccion_id=? AND a.activo=1 AND ast.fecha=? AND ast.tipo='clases' AND ast.estado='Falta' AND ast.justificada={flag} ORDER BY a.apellido_paterno,a.apellido_materno", (idsec, fd))
            for _, r in df_f.iterrows(): dest.append({"Grado": gs, "Alumno": r["Alumno"]})
    filas = [{"J_Grado": todos_just[i]["Grado"] if i < len(todos_just) else "", "J_Alumno": todos_just[i]["Alumno"] if i < len(todos_just) else "", "F_Grado": todos_injust[i]["Grado"] if i < len(todos_injust) else "", "F_Alumno": todos_injust[i]["Alumno"] if i < len(todos_injust) else ""} for i in range(max(len(todos_just), len(todos_injust)))]
    cols = ["Grado/Secc.", "Apellidos y Nombres (JUST)", "Grado/Secc. ", "Apellidos y Nombres (INJUST)"]
    return [(f"FALTAS DEL DIA {fecha}   | JUSTIFICADAS: {len(todos_just)}   | INJUSTIFICADAS: {len(todos_injust)}", pd.DataFrame(filas).rename(columns={"J_Grado": cols[0], "J_Alumno": cols[1], "F_Grado": cols[2], "F_Alumno": cols[3]}) if filas else pd.DataFrame(columns=cols))]
def _generar_hojas_diario(fecha, ids_secs):
    hojas, fd = {}, to_date(fecha)
    for idsec in ids_secs:
        sec = _get_sec(idsec)
        if not sec: continue
        df_cl = leer_df("SELECT a.apellido_paterno||' '||COALESCE(a.apellido_materno,'') AS Apellidos,a.nombres AS Nombres,CASE WHEN ast.estado IS NULL THEN '-' WHEN ast.estado='Puntual' THEN 'P' WHEN ast.estado='Tardanza' THEN 'T' WHEN ast.estado='Permiso' THEN 'PERMISO' WHEN ast.estado='Falta' AND ast.justificada=1 THEN 'J' WHEN ast.estado='Falta' THEN 'F' ELSE ast.estado END AS Estado FROM alumnos a LEFT JOIN asistencias ast ON ast.alumno_id=a.id AND ast.fecha=? AND ast.tipo IN ('clases','evento') WHERE a.seccion_id=? AND a.activo=1 ORDER BY a.apellido_paterno,a.apellido_materno", (fd, idsec))
        if not df_cl.empty: df_cl.insert(0, "N", range(1, len(df_cl) + 1))
        df_rf = leer_df("SELECT a.apellido_paterno||' '||COALESCE(a.apellido_materno,'') AS Apellidos,a.nombres AS Nombres,'Vino' AS Estado,COALESCE(ast.hora,'') AS Hora FROM alumnos a JOIN asistencias ast ON ast.alumno_id=a.id WHERE a.seccion_id=? AND a.activo=1 AND ast.fecha=? AND ast.tipo='reforzamiento' AND ast.estado='Asistio' ORDER BY a.apellido_paterno", (idsec, fd))
        if not df_rf.empty: df_rf.insert(0, "N", range(1, len(df_rf) + 1))
        hojas[f"{sec['grado']} {sec['seccion']} - {sec['turno']}"] = [("ASISTENCIA DE CLASES   (P=Puntual | T=Tardanza | J=Falta just. | F=Falta | PERMISO=azul)", df_cl), ("ALUMNOS QUE VINIERON A REFORZAMIENTO", df_rf)]
    return {"ALUMNOS QUE FALTARON": _hoja_faltaron_dia(fecha, ids_secs), **hojas}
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
def _selector_grado_seccion(clave, titulo="Elige el grado"):
    idsec = st.session_state.get(clave + "_idsec")
    if idsec: return idsec
    idg = st.session_state.get(clave + "_grado")
    if idg:
        g = next((x for x in listar_grados() if x["id"] == idg), None)
        if not g: st.session_state.pop(clave + "_grado", None); st.rerun(); return None
        if st.button("← Regresar a grados", key=clave + "_volver_g"): st.session_state.pop(clave + "_grado", None); st.rerun()
        st.subheader(f"Secciones de {g['nombre']}"); secs = secciones_por_grado(g["id"])
        if not secs: st.info("Sin secciones."); return None
        for s in secs:
            if st.button(f"{s['nombre']}  ({len(alumnos_de_seccion(s['id']))})", width='stretch', key=f"{clave}_s_{s['id']}"): st.session_state[clave + "_idsec"] = s["id"]; st.rerun()
        return None
    st.markdown(f"### {titulo}"); grados = listar_grados()
    if not grados: st.info("No hay grados."); return None
    for g in grados:
        if st.button(f"{g['nombre']}  ({len(secciones_por_grado(g['id']))})", width='stretch', key=f"{clave}_g_{g['id']}"): st.session_state[clave + "_grado"] = g["id"]; st.rerun()
    return None
def _selector_alumno_lista(clave, idsec, on_click_key):
    sec = _get_sec(idsec)
    if not sec: st.warning("Seccion no encontrada."); _reset_selector(clave); st.rerun(); return None
    if st.button("← Regresar a secciones", key=clave + "_volver_s"): st.session_state.pop(clave + "_idsec", None); st.session_state.pop(on_click_key, None); st.rerun()
    st.markdown(f"### {sec['grado']} {sec['seccion']} - Turno {sec['turno']}"); df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos."); return None
    st.caption(f"{len(df)} alumnos. Aprieta un nombre para seleccionarlo.")
    for _, al in df.iterrows():
        if st.button(al["nombre_completo"], width='stretch', key=f"{clave}_al_{al['id']}"): st.session_state[on_click_key] = al["id"]; st.rerun()
    idal = st.session_state.get(on_click_key); return _get_al(idal) if idal else None
def _selector_alumno_accion(clave, idsec, texto_boton, key_boton, on_click_key):
    sec = _get_sec(idsec)
    if not sec: st.warning("Seccion no encontrada."); _reset_selector(clave); st.rerun(); return None
    if st.button("← Regresar a secciones", key=clave + "_volver_s"): st.session_state.pop(clave + "_idsec", None); st.session_state.pop(on_click_key, None); st.rerun()
    st.markdown(f"### {sec['grado']} {sec['seccion']} - Turno {sec['turno']}"); df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos."); return None
    st.caption(f"{len(df)} alumnos. Aprieta '{texto_boton}' en el alumno que necesites.")
    for _, al in df.iterrows():
        c1, c2 = st.columns([5, 1]); c1.markdown(f"<div style='padding: 10px 0; font-size: 15px;'>{al['nombre_completo']}</div>", unsafe_allow_html=True)
        if c2.button(texto_boton, key=f"{key_boton}_{al['id']}", width='stretch'): st.session_state[on_click_key] = al["id"]; st.rerun()
    idal = st.session_state.get(on_click_key); return _get_al(idal) if idal else None
def _reset_selector(clave, on_click_key=None):
    for k in (clave + "_idsec", clave + "_grado"): st.session_state.pop(k, None)
    if on_click_key: st.session_state.pop(on_click_key, None)
def _puerta_puede_operar(fecha):
    fd = to_date(fecha); fer = _cur_one("SELECT descripcion FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='feriado' LIMIT 1", (fd,))
    if fer: return False, f"Feriado / sin clases: {fer['descripcion'] or ''}.", None
    if es_fin_de_semana() and _cur_one("SELECT COUNT(*) AS n FROM dias_especiales WHERE fecha=? AND activo=1 AND tipo='evento'", (fd,))["n"] == 0: return False, "Hoy no es dia laboral.", None
    return True, "", None
def _puerta_escanear(usuario, fecha):
    ok, msg, _ = _puerta_puede_operar(fecha)
    if not ok: (st.info if "Feriado" in msg else st.warning)(msg); return
    for ev in _cur_all("SELECT d.descripcion,d.hora_entrada,COALESCE(t.nombre,'Ambos') AS turno,CASE WHEN (SELECT COUNT(*) FROM dias_especiales_secciones ds WHERE ds.dia_especial_id=d.id)>0 THEN 'algunas secciones' ELSE 'todo el colegio' END AS alcance FROM dias_especiales d LEFT JOIN turnos t ON d.turno_id=t.id WHERE d.fecha=? AND d.activo=1 AND d.tipo='evento' ORDER BY d.hora_entrada", (to_date(fecha),)):
        st.info(f"Evento: **{ev['descripcion']}** — entrada {fmt_time(ev['hora_entrada'])} — {ev['turno']} — {ev['alcance']}")
    if "puerta_qr_mount" not in st.session_state: st.session_state["puerta_qr_mount"] = 0
    escaner_qr_continuo(key=f"puerta_qr_{st.session_state['puerta_qr_mount']}")
def _puerta_manual_alumnos(idsec, usuario):
    sec = _get_sec(idsec)
    if not sec: st.warning("Seccion no encontrada."); return
    if st.button("← Regresar a secciones", key="pm_volver_s"): st.session_state.pop("pm_sel_idsec", None); st.rerun()
    st.markdown(f"### {sec['grado']} {sec['seccion']} - Turno {sec['turno']}"); df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos."); return
    st.caption(f"{len(df)} alumnos. Aprieta MARCAR en cada uno que llegue.")
    for _, al in df.iterrows():
        c1, c2 = st.columns([5, 1]); c1.markdown(f"<div style='padding: 8px 0; font-size: 15px;'>{al['nombre_completo']}</div>", unsafe_allow_html=True)
        if c2.button("Marcar", key=f"pm_marcar_{al['id']}", width='stretch'): _, _, msg, _ = registrar_entrada(al["dni"], usuario, origen="manual"); st.toast(msg); st.rerun()
def _puerta_manual(usuario, fecha):
    ok, msg, _ = _puerta_puede_operar(fecha)
    if not ok: (st.info if "Feriado" in msg else st.warning)(msg); return
    ha, ta = hora_corta(), []
    for t in listar_turnos():
        for v in listar_ventanas(t["id"]):
            if v["hora_apertura"] <= ha <= v["hora_cierre"]: ta.append({"turno_id": t["id"], "turno": t["nombre"], "ventana": v["nombre"]}); break
    if not ta: st.info("No hay ventanas activas en este momento."); return
    st.caption("Ventanas activas: " + " | ".join([f"{t['turno']} ({t['ventana']})" for t in ta])); st.warning("El modo manual es solo para emergencias.")
    idsec = _selector_grado_seccion("pm_sel", "Elige el grado")
    if idsec: _puerta_manual_alumnos(idsec, usuario)
def _buscador_rapido_puerta():
    with st.expander("Buscador rápido de alumnos", expanded=False):
        busqueda = st.text_input("Escribe el nombre o DNI del alumno", placeholder="Ej: Carlos o 74105299", key="busqueda_puerta")
        if busqueda:
            df_res = buscar_alumnos(busqueda, limite=5)
            if df_res.empty: st.warning("No se encontró a ningún alumno con ese nombre/DNI.")
            else:
                for _, al in df_res.iterrows():
                    ast = _cur_one("SELECT estado,hora FROM asistencias WHERE alumno_id=? AND fecha=? AND tipo IN ('clases','evento') ORDER BY hora DESC LIMIT 1", (al["id"], hoy_date()))
                    if ast:
                        est, h = ast["estado"], fmt_time(ast["hora"])
                        if est == "Puntual": st.success(f"**{al['nombre_completo']}** - Asistió PUNTUAL a las {h}")
                        elif est == "Tardanza": st.warning(f"**{al['nombre_completo']}** - Asistió con TARDANZA a las {h}")
                        elif est == "Permiso": st.info(f"**{al['nombre_completo']}** - Tiene PERMISO registrado hoy")
                        elif est == "Falta": st.error(f"**{al['nombre_completo']}** - FALTÓ hoy (No se presentó)")
                    elif alumno_bloqueado(al["id"]): st.error(f"**{al['nombre_completo']}** - ESTÁ BLOQUEADO. No puede entrar.")
                    else: st.info(f"**{al['nombre_completo']}** - Aún no tiene registro de asistencia hoy.")
def vista_puerta():
    usuario, fecha = st.session_state["user"], hoy_str()
    try: _control_faltas()
    except Exception as e: log.warning(f"No se pudieron procesar faltas: {e}")
    st.markdown(f'<div style="background: linear-gradient(135deg, #E87B4A 0%, #D66535 100%); border-radius: 12px; padding: 15px 25px; color: white; display: flex; justify-content: space-between; align-items: center; margin-bottom: 20px; box-shadow: 0 4px 10px rgba(232,123,74,0.2); max-width: 600px; margin-left: auto; margin-right: auto;"><div style="font-size: 20px; font-weight: 800;">Control de Puerta</div><div style="background: rgba(255,255,255,0.2); padding: 6px 12px; border-radius: 8px; font-size: 14px; font-weight: bold;">{fecha}</div></div>', unsafe_allow_html=True)
    _buscador_rapido_puerta()
    if "puerta_modo" not in st.session_state: st.session_state["puerta_modo"] = "Escanear QR"
    modo = st.radio("Modo", ["Escanear QR", "Manual"], key="puerta_modo", horizontal=True, label_visibility="collapsed")
    if modo == "Escanear QR":
        if st.session_state.get("_ultimo_modo") != "Escanear QR": st.session_state["puerta_qr_mount"], st.session_state["_ultimo_modo"] = st.session_state.get("puerta_qr_mount", 0) + 1, "Escanear QR"
        _puerta_escanear(usuario, fecha)
    else: st.session_state["_ultimo_modo"] = "Manual"; _puerta_manual(usuario, fecha)
def vista_bloqueados():
    st.title("Alumnos bloqueados"); usuario, df = st.session_state["user"], listar_bloqueados()
    if df.empty: st.success("No hay alumnos bloqueados actualmente."); return
    st.dataframe(df, width='stretch', hide_index=True); st.markdown("---"); st.subheader("Desbloquear alumno"); clave = "bloq_sel"; idsec = _selector_grado_seccion(clave, "Elige el grado del alumno a desbloquear")
    if not idsec: return
    al = _selector_alumno_accion(clave, idsec, texto_boton="Seleccionar", key_boton="bloq_sel_btn", on_click_key="bloq_al_sel_id")
    if not al: return
    bloq = alumno_bloqueado(al["id"])
    if not bloq:
        st.warning("Este alumno ya no esta bloqueado.")
        if st.button("Volver", key="bloq_volver_sin_bloqueo"): _reset_selector(clave, "bloq_al_sel_id"); st.rerun()
        return
    st.markdown("---"); st.markdown(f"### Desbloquear a {al['apellido_paterno']} {(al['apellido_materno'] or '')}, {al['nombres']}"); st.markdown(f"**DNI:** {al['dni']}  \n**{al['grado']} {al['seccion']}** — Turno {al['turno']}")
    st.info(f"Motivo del bloqueo: **{bloq['motivo']}**  \nFecha de bloqueo: **{bloq['fecha_inicio']}**")
    with st.expander("Historial completo de bloqueos", expanded=False): st.dataframe(historial_bloqueos_alumno(al["id"]), width='stretch', hide_index=True)
    st.markdown("---"); motivo = st.text_input("Motivo de desbloqueo (obligatorio)", key=f"bloq_motivo_{al['id']}")
    if confirmar_accion(f"bloq_{al['id']}", texto_boton="Desbloquear alumno", texto_check="¿Estas seguro de desbloquear a este alumno?"):
        if not motivo.strip(): st.error("El motivo es obligatorio.")
        else: liberar_bloqueo(al["id"], usuario, motivo.strip()); st.toast(f"Alumno {al['nombres']} desbloqueado."); _reset_selector(clave, "bloq_al_sel_id"); st.rerun()
    if st.button("Cancelar", key=f"bloq_cancel_{al['id']}"): _reset_selector(clave, "bloq_al_sel_id"); st.rerun()
def vista_panel_direccion():
    from datetime import datetime, timedelta
    import pandas as pd
    import plotly.express as px

    try:
        _control_faltas()
    except Exception as e:
        log.warning(f"No se pudieron procesar faltas: {e}")

    st.title("Panel de Dirección - Inteligencia de Datos")
    fecha = hoy_str()
    turnos_info = _turnos_para_panel()

    if not turnos_info:
        st.info("No hay turnos configurados.")
        return

    etiquetas = [
        f"{i['turno']['nombre']} ({'EN CURSO' if i['estado'] == 'activo' else 'CERRADO'})"
        for i in turnos_info
    ]
    sel = st.radio(
        "Turno",
        etiquetas,
        horizontal=True,
        key="panel_dir_turno",
        label_visibility="collapsed",
    )
    info = turnos_info[etiquetas.index(sel)]
    turno, ventana, estado = info["turno"], info["ventana"], info["estado"]

    if estado == "activo":
        st.success(
            f"Turno **{turno['nombre']}** en curso — ventana: {ventana['nombre']} "
            f"({ventana['hora_apertura']} a {ventana['hora_cierre']})"
        )
    else:
        st.info(f"Turno **{turno['nombre']}** ya cerro — ventana: {ventana['nombre']}")

    if st.button("Actualizar Datos", key="refresh_panel"):
        procesar_faltas_parciales()
        st.rerun()

    st.subheader(f"Análisis Visual del Turno {turno['nombre']}")
    m = metricas_dia_turno(fecha, turno["id"])
    cmap = {"Puntuales": "#43A047", "Tardanzas": "#F59E0B", "Faltas": "#E53935"}

    c_izq, c_der = st.columns(2)
    with c_izq:
        df_pie = pd.DataFrame(
            {
                "Estado": ["Puntuales", "Tardanzas", "Faltas"],
                "Cantidad": [m["puntuales"], m["tardanzas"], m["faltas"]],
            }
        )
        if df_pie["Cantidad"].sum() == 0:
            st.info("Sin datos de asistencia para graficar hoy.")
        else:
            fig_pie = px.pie(
                df_pie,
                names="Estado",
                values="Cantidad",
                color="Estado",
                hole=0.4,
                color_discrete_map=cmap,
                title="Distribución de Asistencia (Hoy)",
            )
            fig_pie.update_traces(textposition="inside", textinfo="percent+label")
            fig_pie.update_layout(margin=dict(t=40, b=0, l=0, r=0))
            st.plotly_chart(fig_pie, use_container_width=True)

    with c_der:
        df_bar = pd.DataFrame(
            [
                {
                    "Turno": ti["turno"]["nombre"],
                    "Puntuales": mt["puntuales"],
                    "Tardanzas": mt["tardanzas"],
                    "Faltas": mt["faltas"],
                }
                for ti in turnos_info
                for mt in [metricas_dia_turno(fecha, ti["turno"]["id"])]
            ]
        )
        if not df_bar.empty:
            fig_bar = px.bar(
                df_bar.melt(id_vars="Turno", var_name="Estado", value_name="Cantidad"),
                x="Turno",
                y="Cantidad",
                color="Estado",
                barmode="group",
                color_discrete_map=cmap,
                title="Comparativa por Turno",
            )
            fig_bar.update_layout(
                margin=dict(t=40, b=0, l=0, r=0),
                xaxis_title="Turno",
                yaxis_title="Cantidad",
            )
            st.plotly_chart(fig_bar, use_container_width=True)

    st.divider()
    st.subheader("Tendencia de Tardanzas (Últimos 5 días)")
    df_tend = leer_df(
        "SELECT fecha,COUNT(*) as cantidad FROM tardanzas WHERE fecha>=? GROUP BY fecha ORDER BY fecha ASC",
        ((datetime.now() - timedelta(days=5)).strftime("%Y-%m-%d"),),
    )
    if not df_tend.empty:
        df_tend["fecha"] = df_tend["fecha"].astype(str)
        fig_line = px.area(
            df_tend,
            x="fecha",
            y="cantidad",
            title="Evolución Diaria de Tardanzas",
            color_discrete_sequence=["#E87B4A"],
        )
        fig_line.update_traces(line_width=3, marker_size=8)
        fig_line.update_layout(margin=dict(t=40, b=0, l=0, r=0))
        st.plotly_chart(fig_line, use_container_width=True)
    else:
        st.info("No hay suficientes datos históricos para mostrar la tendencia.")

    st.divider()
    st.subheader("Alumnos en Riesgo (Faltas Acumuladas)")
    df_riesgo = leer_df(
        "SELECT a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno,"
        "g.nombre AS Grado,s.nombre AS Seccion,COUNT(*) AS Faltas_Injustificadas "
        "FROM asistencias ast JOIN alumnos a ON ast.alumno_id=a.id "
        "JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id "
        "WHERE ast.estado='Falta' AND ast.justificada=0 AND ast.fecha>=? "
        "GROUP BY a.id HAVING COUNT(*)>=3 ORDER BY Faltas_Injustificadas DESC LIMIT 10",
        ((datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d"),),
    )
    if not df_riesgo.empty:
        st.dataframe(df_riesgo, use_container_width=True, hide_index=True)
    else:
        st.success("Excelente. No hay alumnos con más de 3 faltas en los últimos 30 días.")
def _rep_dl_btns(hojas, base, kp):
    pdf, hx = generar_pdf_multilhoja(hojas, base.replace("_", " ")), {(n + "_" + tb)[:31]: df for n, b in hojas.items() for tb, df in b}
    c1, c2 = st.columns(2)
    c1.download_button("Descargar PDF", pdf, f"{base}.pdf", "application/pdf", key=f"rep_dl_{kp}_pdf", type="primary")
    if hx: c2.download_button("Descargar Excel", df_a_xlsx_multilhoja(hx), f"{base}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key=f"rep_dl_{kp}_xlsx")
def _rep_seleccionar_seccion(usuario):
    rol, permitidas = usuario["rol"], None
    if rol == "Auxiliar":
        permitidas = [f["seccion_id"] for f in _cur_all("SELECT seccion_id FROM auxiliar_secciones WHERE usuario_id=?", (usuario["id"],))]
        if not permitidas: st.info("No tienes secciones asignadas. Contacta al Admin."); return
    if st.session_state.get("rep_idsec"): _rep_pantalla_tipos(st.session_state["rep_idsec"]); return
    idg = st.session_state.get("rep_grado_sel")
    if idg:
        g = next((x for x in listar_grados() if x["id"] == idg), None)
        if not g: st.session_state.pop("rep_grado_sel", None); st.rerun(); return
        if st.button("← Regresar a grados", key="rep_volver_g"): st.session_state.pop("rep_grado_sel", None); st.rerun()
        st.subheader(f"Secciones de {g['nombre']}"); secs = [s for s in secciones_por_grado(g["id"]) if permitidas is None or s["id"] in permitidas]
        if not secs: st.info("No hay secciones visibles para este grado."); return
        for s in secs:
            if st.button(f"{s['nombre']}  ({len(alumnos_de_seccion(s['id']))})", width='stretch', key="rep_s_" + str(s["id"])): st.session_state["rep_idsec"] = s["id"]; st.rerun()
        return
    st.markdown("### Elige el grado")
    if rol == "Auxiliar" and permitidas:
        st.markdown("---"); st.markdown("**Descargar Reporte Diario de TODAS mis secciones**")
        if st.button("Descargar Reporte Diario (todas mis secciones)", type="primary", width='stretch', key="rep_dl_todas_diario"):
            hojas = _generar_hojas_diario(hoy_str(), permitidas)
            if not hojas: st.warning("Sin datos para hoy.")
            else: st.download_button("Guardar PDF", generar_pdf_multilhoja(hojas, "Reporte Diario - " + hoy_str()), f"Reporte_diario_todas_{hoy_str()}.pdf", "application/pdf", width='stretch', key="rep_dl_todas_diario_pdf")
        st.markdown("---")
    gm = [{"grado": g, "n": len(secs)} for g in listar_grados() for secs in [[s for s in secciones_por_grado(g["id"]) if permitidas is None or s["id"] in permitidas]] if secs]
    if not gm: st.info("No hay secciones disponibles."); return
    for it in gm:
        if st.button(f"{it['grado']['nombre']}  ({it['n']})", width='stretch', key="rep_g_" + str(it["grado"]["id"])): st.session_state["rep_grado_sel"] = it["grado"]["id"]; st.rerun()
def _rep_pantalla_tipos(idsec):
    sec = _get_sec(idsec)
    if not sec: st.warning("Seccion no encontrada."); st.session_state.pop("rep_idsec", None); st.rerun(); return
    if st.button("← Regresar a secciones", key="rep_volver_secciones"): st.session_state.pop("rep_idsec", None); st.session_state.pop("rep_tipo", None); st.rerun()
    st.subheader(f"{sec['grado']} {sec['seccion']} - Turno {sec['turno']}"); hoy = ahora().date()
    ult_lab = date(hoy.year, hoy.month, monthrange(hoy.year, hoy.month)[1])
    while ult_lab.weekday() >= 5: ult_lab -= timedelta(days=1)
    cierre_activo = hoy >= ult_lab; st.markdown("### Elige el tipo de reporte"); c1, c2, c3 = st.columns(3)
    if c1.button("Reporte Diario", width='stretch', key="rep_tipo_btn_diario"): st.session_state["rep_tipo"], st.session_state["rep_idsec_val"] = "diario", idsec; st.rerun()
    if cierre_activo:
        if c2.button("Cierre Mensual", width='stretch', key="rep_tipo_btn_mensual"): st.session_state["rep_tipo"], st.session_state["rep_idsec_val"] = "mensual", idsec; st.rerun()
    else: c2.button("Cierre Mensual", width='stretch', disabled=True, key="rep_tipo_btn_mensual_disabled", help=f"Se activa a partir del {ult_lab}.")
    if c3.button("Reporte General", width='stretch', key="rep_tipo_btn_general"): st.session_state["rep_tipo"], st.session_state["rep_idsec_val"] = "general", idsec; st.rerun()
    if not cierre_activo: st.caption(f"El Cierre Mensual se activara el **{ult_lab}**.")
    if st.session_state.get("rep_tipo") and st.session_state.get("rep_idsec_val") == idsec:
        if st.button("← Regresar a tipos", key="rep_volver_tipos"): st.session_state.pop("rep_tipo", None); st.rerun()
        st.markdown("---"); tipo = st.session_state["rep_tipo"]
        if tipo in ("diario", "mensual"): _rep_mostrar_reporte(idsec, tipo, hoy - timedelta(days=30), hoy)
        elif tipo == "general": _rep_general_por_turno_admin()
def _rep_mostrar_reporte(idsec, tipo, desde, hasta):
    procesar_faltas_parciales(); sec = _get_sec(idsec)
    if not sec: st.warning("Seccion no encontrada."); st.session_state.pop("rep_idsec_val", None); st.session_state.pop("rep_tipo", None); st.rerun(); return
    if st.button("← Regresar a tipos de reporte", key="rep_volver_tipos_desde_mostrar"): st.session_state.pop("rep_tipo", None); st.session_state.pop("rep_idsec_val", None); st.rerun()
    if tipo == "diario":
        st.subheader(f"Reporte Diario - {sec['grado']} {sec['seccion']}")
        fs = st.date_input("Selecciona el día del reporte", value=ahora().date(), key="rep_fecha_sel").strftime("%Y-%m-%d")
        st.info(f"ATENCIÓN AUXILIAR: Este reporte es hasta las **{ahora().strftime('%H:%M:%S')}**"); hojas = _generar_hojas_diario(fs, [idsec])
        if not hojas: st.info(f"Sin datos para el día {fs}."); return
        _rep_dl_btns(hojas, f"Reporte_diario_{sec['grado']}_{sec['seccion']}_{fs}", "diario")
    elif tipo == "mensual":
        hoy = ahora().date(); st.subheader(f"Cierre Mensual - {sec['grado']} {sec['seccion']}"); c1, c2 = st.columns(2)
        ms, ans = c1.selectbox("Mes", range(1, 13), index=hoy.month - 1, format_func=lambda x: MESES_ES[x], key="rep_mes_sel"), c2.number_input("Año", min_value=2020, max_value=2030, value=hoy.year, key="rep_ano_sel")
        hojas = _generar_hojas_mensual(ms, ans, [idsec])
        if not hojas: st.info("Sin datos para este mes."); return
        _rep_dl_btns(hojas, f"Cierre_mensual_{sec['grado']}_{sec['seccion']}_{MESES_ES[ms]}_{ans}", "mensual")
    elif tipo == "general": _rep_general_por_turno_admin()
def _rep_general_por_turno_admin():
    st.subheader("Reporte general por auxiliar"); st.caption("Muestra TODAS las secciones del turno. Si no hay asistencias, aparecen con 0."); turnos = listar_turnos()
    if not turnos: st.info("Sin turnos configurados."); return
    ops = {t["nombre"]: t["id"] for t in turnos}; sel_t = st.selectbox("Turno", list(ops.keys()), key="repgen_turno"); id_t = ops[sel_t]
    vc = next((v for v in listar_ventanas(id_t) if v["tipo"] == "clases"), None)
    if not vc: st.warning("Este turno no tiene ventana de clases configurada."); return
    if hora_corta() < vc["hora_cierre"]: st.warning(f"**No se puede generar el reporte todavia.** La ventana de clases de {sel_t} aun esta abierta (cierra a las {vc['hora_cierre']})."); return
    hoy_d = ahora().date(); c1, c2 = st.columns(2); desde, hasta = c1.date_input("Desde", hoy_d, key="repgen_desde"), c2.date_input("Hasta", hoy_d, key="repgen_hasta")
    if desde > hasta: st.error("La fecha Desde no puede ser mayor que Hasta."); return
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
    if df.empty: st.warning("No hay secciones creadas en este turno."); return
    df["total"] = df["puntuales"] + df["faltas"]; st.markdown("---"); st.markdown(f"**Turno {sel_t}** — del {desde} al {hasta}"); st.caption(f"{len(df)} secciones en este turno."); filas = []
    for aux in df["auxiliar"].unique().tolist():
        da = df[df["auxiliar"] == aux]
        for _, r in da.iterrows(): filas.append({"Auxiliar": aux, "Grado": r["grado"], "Seccion": r["seccion"], "Puntuales": int(r["puntuales"]), "Faltas": int(r["faltas"]), "Total": int(r["total"])})
        filas.append({"Auxiliar": f"  >> Subtotal {aux}", "Grado": "", "Seccion": "", "Puntuales": int(da["puntuales"].sum()), "Faltas": int(da["faltas"].sum()), "Total": int(da["total"].sum())})
    filas.append({"Auxiliar": "TOTAL GENERAL", "Grado": "", "Seccion": "", "Puntuales": int(df["puntuales"].sum()), "Faltas": int(df["faltas"].sum()), "Total": int(df["total"].sum())})
    df_exp = pd.DataFrame(filas); st.dataframe(df_exp, width='stretch', hide_index=True); st.markdown("---"); st.markdown("### Descargar"); c1, c2 = st.columns(2)
    c1.download_button("Excel", df_a_xlsx(df_exp, "General por auxiliar"), f"Reporte_general_{sel_t}_{desde}_{hasta}.xlsx", width='stretch', key="repgen_dl_x")
    c2.download_button("PDF", generar_pdf_tabla_ancha(df_exp, f"Reporte general {sel_t}", f"{desde} a {hasta}"), f"Reporte_general_{sel_t}_{desde}_{hasta}.pdf", "application/pdf", width='stretch', key="repgen_dl_p")
def vista_reportes():
    st.title("Reportes y Consultas"); usuario = st.session_state["user"]; rol = usuario["rol"]
    if not st.session_state.get("_rep_iniciado"):
        for k in ["rep_grado_sel", "rep_idsec", "rep_tipo", "rep_idsec_val", "rep_desde_val", "rep_hasta_val", "rep_modo_admin"]: st.session_state.pop(k, None)
        st.session_state["_rep_iniciado"] = True
    if rol == "Admin":
        modo = st.radio("Modo", ["Por seccion", "Reporte general por auxiliar"], key="rep_modo_admin", horizontal=True, label_visibility="collapsed")
        if modo == "Reporte general por auxiliar":
            if st.button("← Volver a reportes por seccion", key="rep_volver_modo"): st.session_state.pop("rep_modo_admin", None); st.session_state["_rep_iniciado"] = False; st.rerun()
            _rep_general_por_turno_admin(); return
    if st.session_state.get("rep_tipo") and st.session_state.get("rep_idsec_val"): _rep_mostrar_reporte(st.session_state.get("rep_idsec_val"), st.session_state.get("rep_tipo"), ahora().date() - timedelta(days=30), ahora().date()); return
    if st.session_state.get("rep_idsec"): _rep_pantalla_tipos(st.session_state["rep_idsec"]); return
    _rep_seleccionar_seccion(usuario)
def _frag_crear_alumno():
    st.subheader("Crear alumno manualmente"); grados = listar_grados()
    if not grados: st.warning("No hay grados."); return
    c1, c2 = st.columns(2); dni, nom, pat = c1.text_input("DNI * (8 digitos)", max_chars=8, key="nue_al_dni"), c1.text_input("Nombres *", key="nue_al_nom"), c1.text_input("Apellido Paterno *", key="nue_al_pat")
    mat, g = c2.text_input("Apellido Materno", key="nue_al_mat"), c2.selectbox("Grado *", grados, format_func=lambda x: x["nombre"], key="nue_al_grado")
    secs = secciones_por_grado(g["id"]) if g else []; s = c2.selectbox("Seccion *", secs, format_func=lambda x: x["nombre"], key=f"nue_al_sec_{g['id'] if g else 0}") if secs else None
    c3, c4 = st.columns(2); apo, tel = c3.text_input("Apoderado (opcional)", key="nue_al_apo"), c4.text_input("Telefono (opcional)", key="nue_al_tel")
    if confirmar_accion("nue_al", "Crear alumno", "¿Estas seguro de crear este alumno?"):
        if not dni or not nom or not pat or not s: st.error("Completa obligatorios.")
        elif not re.fullmatch(r"\d{8}", dni.strip()): st.error("DNI invalido (8 digitos).")
        else:
            ok, msg = crear_alumno(dni.strip(), nom.strip(), pat.strip(), mat.strip(), s["id"], apo.strip(), tel.strip(), st.session_state["user"])
            if ok:
                for k in ["nue_al_dni", "nue_al_nom", "nue_al_pat", "nue_al_mat", "nue_al_apo", "nue_al_tel"]: st.session_state.pop(k, None)
            _ok_rerun(ok, msg)
def _frag_editar_alumno():
    st.subheader("Editar alumno"); idg, ids, texto = filtros_grado_seccion_nombre("ed_al")
    if not (texto or idg): st.info("Selecciona un grado o busca por nombre/DNI para empezar."); return
    df = buscar_alumnos(texto, idg, ids, limite=50)
    if df.empty: st.info("Sin coincidencias."); return
    ops = {f"{r['nombre_completo']} - {r['grado']} {r['seccion']}": r["id"] for _, r in df.iterrows()}; idal = ops[st.selectbox("Alumno", list(ops.keys()), key="ed_sel")]
    datos = _cur_one("SELECT a.*,g.id AS grado_id,g.nombre AS grado,s.id AS seccion_id,s.nombre AS seccion FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE a.id=?", (idal,))
    if not datos: st.error("Alumno no encontrado."); return
    st.info(f"**{datos['nombres']} {datos['apellido_paterno']}** — DNI: {datos['dni']} (no editable) — Actualmente en **{datos['grado']} {datos['seccion']}**")
    c1, c2 = st.columns(2); apo, tel = c1.text_input("Apoderado", value=datos["nombre_apoderado"] or "", key=f"ed_apo_{idal}"), c1.text_input("Telefono", value=datos["telefono_apoderado"] or "", key=f"ed_tel_{idal}")
    grados = listar_grados(); g = c2.selectbox("Grado *", grados, index=next((i for i, x in enumerate(grados) if x["id"] == datos["grado_id"]), 0), format_func=lambda x: x["nombre"], key=f"ed_grado_{idal}")
    secs = secciones_por_grado(g["id"]) if g else []
    conteo = {x["id"]: _cur_one("SELECT COUNT(*) AS n FROM alumnos WHERE seccion_id=? AND activo=1", (x["id"],))["n"] for x in secs}
    s = c2.selectbox("Seccion *", secs, index=next((i for i, x in enumerate(secs) if x["id"] == datos["seccion_id"]), 0), format_func=lambda x: f"{x['nombre']}  ({conteo.get(x['id'], 0)} alumnos)", key=f"ed_seccion_{idal}_{g['id'] if g else 0}")
    if (g and g["id"] != datos["grado_id"]) or (s and s["id"] != datos["seccion_id"]): st.warning(f"Mover a **{datos['grado']} {datos['seccion']}** -> **{g['nombre']} {s['nombre'] if s else '?'}**")
    if confirmar_accion(f"ed_al_{idal}", "Guardar cambios", "¿Estas seguro de guardar estos cambios?"):
        if not g or not s: st.error("Selecciona grado y sección.")
        else: _ok_rerun(*editar_alumno(idal, apo, tel, s["id"], datos["dni"], st.session_state["user"]))
def _frag_listar_alumnos():
    idg, ids, texto = filtros_grado_seccion_nombre("list_al"); st.markdown("---")
    if st.button("Buscar Alumnos", type="primary", width='stretch'): st.session_state["_realizar_busqueda_alumnos"] = True
    if st.session_state.get("_realizar_busqueda_alumnos"):
        if not idg and not ids and not texto: st.info("Selecciona un grado, una sección o escribe un nombre para buscar."); return
        df = buscar_alumnos(texto, idg, ids, limite=500); st.write(f"**{len(df)} alumnos encontrados**")
        if df.empty: st.info("Sin resultados para esta búsqueda."); return
        df_m = df[['nombre_completo', 'grado', 'seccion', 'turno', 'dni']].copy(); df_m.columns = ["Apellidos y Nombres", "Grado", "Sección", "Turno", "DNI"]
        st.dataframe(df_m, width='stretch', hide_index=True); st.markdown("---"); st.subheader("Ver perfil de un alumno")
        ops = {f"{r['nombre_completo']} - {r['grado']} {r['seccion']}": r["id"] for _, r in df.iterrows()}; sel = st.selectbox("Selecciona el alumno", list(ops.keys()), key="perfil_sel_lista")
        if st.button("Ver perfil completo", width='stretch'): st.session_state["perfil_alumno_id"], st.session_state["_realizar_busqueda_alumnos"] = ops[sel], False; st.rerun()
def vista_alumnos():
    st.title("Alumnos"); pid = st.session_state.get("perfil_alumno_id")
    if pid: _perfil_alumno(pid); return
    tabs = st.tabs(["Listar", "Crear", "Editar"])
    with tabs[0]: _frag_listar_alumnos()
    with tabs[1]: _frag_crear_alumno()
    with tabs[2]: _frag_editar_alumno()
def vista_grados_secciones():
    import plotly.express as px; st.title("Grados y Secciones"); st.caption("Vista de referencia. Las secciones se crean automáticamente al importar el Excel de alumnos.")
    df = leer_df("SELECT g.nombre AS Grado,s.nombre AS Seccion,t.nombre AS Turno,(SELECT COUNT(*) FROM alumnos a WHERE a.seccion_id=s.id AND a.activo=1) AS Alumnos FROM secciones s JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id ORDER BY t.nombre,g.nombre,s.nombre")
    if df.empty: st.info("No hay secciones creadas todavía."); return
    st.subheader("Distribución de Alumnos por Grado y Turno"); st.plotly_chart(px.bar(df, x="Alumnos", y="Grado", color="Turno", orientation='h', barmode='group', title="Alumnos por Grado y Turno", color_discrete_sequence=["#E87B4A", "#2E86C1"]), use_container_width=True)
    st.markdown("---"); st.subheader("Detalle por Grado"); grados_disp = df["Grado"].unique().tolist(); tabs = st.tabs(grados_disp)
    for i, grado in enumerate(grados_disp):
        with tabs[i]:
            df_g = df[df["Grado"] == grado].copy()
            for turno in ["Mañana", "Tarde"]:
                df_t = df_g[df_g["Turno"] == turno]
                if df_t.empty: continue
                st.markdown(f"**Turno {turno}**"); df_m = df_t[["Seccion", "Alumnos"]].copy(); df_m.columns = ["Sección", "Cantidad de Alumnos"]
                st.dataframe(df_m.sort_values("Sección"), width='stretch', hide_index=True, use_container_width=True); st.markdown("<br>", unsafe_allow_html=True)
def vista_carnets():
    st.title("Carnets QR")
    if st.session_state.get("carn_ver_seccion"): _carnets_ver_seccion(st.session_state["carn_ver_seccion"]); return
    st.markdown("### Descargar por sección"); st.caption("Selecciona un grado para ver sus secciones y generar los carnets."); grados = listar_grados()
    if not grados: st.warning("No hay grados registrados."); return
    og = {g["nombre"]: g["id"] for g in grados}; g_sel = st.selectbox("Selecciona el grado", list(og.keys()), key="carn_grado_selbox"); secs = secciones_por_grado(og[g_sel])
    if not secs: st.info(f"El grado {g_sel} no tiene secciones creadas todavía."); return
    st.markdown(f"**Secciones de {g_sel}:**"); st.caption("Selecciona una sección para entrar."); os_map = {f"{s['nombre']} ({len(alumnos_de_seccion(s['id']))} alumnos)": s["id"] for s in secs}; s_sel = st.selectbox("Selecciona la sección", list(os_map.keys()), key="carn_sec_selbox")
    if st.button("Entrar a la sección", type="primary", width='stretch'): st.session_state["carn_ver_seccion"] = os_map[s_sel]; st.rerun()
def _carnets_ver_seccion(idsec):
    sec = _get_sec(idsec)
    if not sec: st.warning("Seccion no encontrada."); st.session_state.pop("carn_ver_seccion", None); return
    if st.button("← Regresar a grados", key="carn_volver"): st.session_state.pop("carn_ver_seccion", None); st.rerun()
    st.subheader(f"{sec['grado']} {sec['seccion']} - Turno {sec['turno']}"); df = alumnos_de_seccion(idsec)
    if df.empty: st.info("Sin alumnos activos."); return
    if "canasta_carnets" not in st.session_state: st.session_state["canasta_carnets"] = []
    st.markdown("---"); st.markdown("### 1. Generar Carnet Individual (de este salón)"); c1, c2 = st.columns([3, 1]); ops_a = {al["nombre_completo"]: al["id"] for _, al in df.iterrows()}
    al_sel = c1.selectbox("Selecciona un alumno", list(ops_a.keys()), label_visibility="collapsed"); dni_sel = df[df["id"] == ops_a[al_sel]]["dni"].values[0]; pdf_ind = pdf_carnet_individual(dni_sel)
    if pdf_ind: c2.download_button("Descargar Carnet", pdf_ind, f"carnet_{dni_sel}.pdf", "application/pdf", width='stretch')
    st.markdown("---"); st.markdown("### 2. Generar PDF de Todo el Salón"); st.caption("Genera un PDF con todos los alumnos de esta sección.")
    if st.button("Generar PDF del Salón Completo", type="primary", width='stretch'):
        with st.spinner("Generando PDF..."): pdf = pdf_carnets_por_seccion(idsec)
        if pdf: st.download_button("Guardar PDF del Salón", pdf, f"carnets_{sec['grado']}{sec['seccion']}.pdf", "application/pdf", width='stretch', key="dl_salon")
    st.markdown("---"); st.markdown("### 3. Generar PDF de Seleccionados (Cualquier Salón)"); st.caption("Busca a cualquier alumno del colegio (por nombre o DNI) para agregarlo a la lista.")
    busq = st.text_input("Buscar alumno por nombre o DNI", key="buscar_al_global", placeholder="Ej: Juan o 74105299")
    if busq:
        df_g = buscar_alumnos(texto=busq, limite=10)
        if df_g.empty: st.info("No se encontraron alumnos con esa búsqueda.")
        else:
            og = {f"{r['nombre_completo']} - {r['grado']} {r['seccion']}": r["id"] for _, r in df_g.iterrows()}; ag_sel = st.selectbox("Selecciona el alumno encontrado", list(og.keys()), key="global_al_sel")
            if st.button("Agregar a la Lista", width='stretch'):
                ida = og[ag_sel]
                if ida not in st.session_state["canasta_carnets"]: st.session_state["canasta_carnets"].append(ida); st.toast(f"{ag_sel} agregado a la lista."); st.rerun()
                else: st.warning("Ese alumno ya está en la lista.")
    canasta = st.session_state["canasta_carnets"]
    if canasta:
        st.markdown("---"); st.info(f"Tienes **{len(canasta)}** alumno(s) en la lista de seleccionados.")
        detalles = [dict(r) for r in _cur_all(f"SELECT a.id,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS nombre,g.nombre AS grado,s.nombre AS seccion FROM alumnos a JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE a.id IN ({','.join('?'*len(canasta))})", canasta)]
        for d in detalles:
            c1, c2 = st.columns([4, 1]); c1.write(f"{d['nombre']} ({d['grado']} {d['seccion']})")
            if c2.button("Quitar", key=f"rm_canasta_{d['id']}"): st.session_state["canasta_carnets"].remove(d["id"]); st.rerun()
        c1, c2 = st.columns(2)
        if c1.button("Vaciar Lista", width='stretch'): st.session_state["canasta_carnets"] = []; st.rerun()
        if c2.button("Generar PDF de la Lista", type="primary", width='stretch'):
            with st.spinner("Generando PDF..."): pdf = pdf_carnets_seleccionados(canasta, titulo="Carnets Seleccionados")
            if pdf: st.download_button("Guardar PDF Seleccionados", pdf, "carnets_seleccionados.pdf", "application/pdf", width='stretch', key="dl_canasta")
def vista_ventanas():
    st.title("Ventanas de asistencia"); st.caption("Desliza las barras para ajustar los horarios. No necesitas teclado."); opts_h = [f"{h:02d}:{m:02d}" for h in range(24) for m in range(0, 60, 5)]
    for turno in listar_turnos():
        st.subheader("Turno " + turno['nombre']); vt = listar_ventanas(turno["id"])
        for v in vt:
            with st.expander(f"{v['nombre']} ({v['tipo']})", expanded=True):
                def slider_hora(label, h_str, kp):
                    if h_str not in opts_h: h, m = map(int, h_str.split(":")); m = round(m / 5) * 5; m, h = (0, (h + 1) % 24) if m >= 60 else (m, h); h_str = f"{h:02d}:{m:02d}"
                    sel = st.select_slider(label, options=opts_h, value=h_str, key=f"{kp}_{v['id']}", label_visibility="collapsed")
                    st.markdown(f"<div style='text-align:center; font-size:24px; font-weight:bold; margin-top:-15px;'>{sel}</div>", unsafe_allow_html=True); return sel
                st.markdown("**Apertura:**"); ap = slider_hora("Apertura", v["hora_apertura"], "ap"); st.markdown("**Límite Puntual:**"); lim = slider_hora("Límite", v["hora_limite_puntual"] or v["hora_apertura"], "lim"); st.markdown("**Cierre:**"); ci = slider_hora("Cierre", v["hora_cierre"], "ci")
                hay_choque = False
                for ov in vt:
                    if ov["id"] != v["id"] and (ap < ov["hora_cierre"]) and (ci > ov["hora_apertura"]): st.warning(f"⚠️ Ojo: Este horario se cruza con **{ov['nombre']}** ({ov['hora_apertura']} - {ov['hora_cierre']})."); hay_choque = True; break
                if confirmar_accion(f"vent_{v['id']}", "Guardar cambios", "¿Guardar este horario?"):
                    if lim > ci: st.error("Error: El límite puntual no puede ser mayor al cierre.")
                    elif ap > lim: st.error("Error: La apertura no puede ser mayor al límite.")
                    elif hay_choque: st.error("Error: No se puede guardar porque hay un choque de horario. Ajusta las barras.")
                    else: escribir("UPDATE ventanas SET hora_apertura=?,hora_limite_puntual=?,hora_cierre=? WHERE id=?", (ap, lim, ci, v["id"])); auditar(st.session_state["user"]["usuario"], f"Edito ventana id={v['id']}"); st.toast("Ventana actualizada correctamente."); st.rerun()
def puede_gestionar_usuario(usuario_actual, id_objetivo):
    obj = _cur_one("SELECT id,rol,es_principal,usuario FROM usuarios WHERE id=?", (id_objetivo,))
    if not obj: return False, "Usuario no encontrado."
    if id_objetivo == usuario_actual["id"]: return False, "Para cambiar tus datos usa Mi cuenta."
    if (usuario_actual.get("es_principal") or 0) == 1: return True, ""
    return (False, "No tienes permisos para gestionar a un Admin.") if obj["rol"] == "Admin" else (True, "")
def _usuario_form_editar(idu):
    usuario = st.session_state["user"]; sp = (usuario.get("es_principal") or 0) == 1; datos = _cur_one("SELECT * FROM usuarios WHERE id=?", (idu,))
    if not datos: st.error("Usuario no encontrado."); return
    c1, c2 = st.columns(2); u, n = c1.text_input("Usuario", value=datos["usuario"], key=f"eu_u_{idu}"), c1.text_input("Nombres", value=datos["nombres"], key=f"eu_n_{idu}")
    p, roles_e = c2.text_input("Nueva contraseña (opcional)", type="password", key=f"eu_p_{idu}"), (["Admin", "Direccion", "Auxiliar"] if sp else ["Direccion", "Auxiliar"])
    r, act = c2.selectbox("Rol", roles_e, index=(roles_e.index(datos["rol"]) if datos["rol"] in roles_e else 0), key=f"eu_r_{idu}"), c2.checkbox("Activo", value=bool(datos["activo"]), key=f"eu_a_{idu}")
    if confirmar_accion(f"eu_{idu}", "Guardar cambios", "¿Estas seguro de guardar los cambios de este usuario?"):
        u_norm = u.strip().lower()
        with cursor() as (con, cur):
            cur.execute("SELECT id FROM usuarios WHERE LOWER(usuario)=? AND id!=?", (u_norm, idu))
            if cur.fetchone(): st.error("Ya existe otro usuario con ese nombre.")
            else:
                if p: cur.execute("UPDATE usuarios SET usuario=?,nombres=?,rol=?,password=?,activo=? WHERE id=?", (u_norm, n, r, hashear_password(p), 1 if act else 0, idu))
                else: cur.execute("UPDATE usuarios SET usuario=?,nombres=?,rol=?,activo=? WHERE id=?", (u_norm, n, r, 1 if act else 0, idu))
                auditar(usuario["usuario"], "Edito usuario " + u_norm); st.session_state["_aviso_usuarios"] = {"tipo": "ok", "msg": "Usuario editado."}; st.session_state.pop(f"_editando_u_{idu}", None); st.rerun()
def _frag_usuarios_botones():
    usuario = st.session_state["user"]; sp = (usuario.get("es_principal") or 0) == 1
    st.markdown("### Buscar Usuarios"); st.caption("Selecciona un filtro para cargar la lista (ahorra memoria al no mostrar todo de golpe)."); c1, c2 = st.columns(2)
    f_rol, f_nom = c1.selectbox("Filtrar por Rol", ["Todos", "Admin", "Direccion", "Auxiliar"], key="usr_filtro_rol"), c2.text_input("Buscar por nombre o usuario", key="usr_filtro_nombre", placeholder="Ej: admin")
    if st.button("Buscar Usuarios", type="primary", width='stretch'): st.session_state["_buscar_usuarios_activado"] = True
    if st.session_state.get("_buscar_usuarios_activado"):
        if f_rol == "Todos" and not f_nom.strip(): st.info("Selecciona un rol o escribe un nombre para buscar."); return
        q, params = "SELECT id,usuario,rol,nombres,activo,ultimo_login,es_principal FROM usuarios WHERE 1=1", []
        if not sp: q += " AND (id=? OR rol!='Admin')"; params.append(usuario["id"])
        if f_rol != "Todos": q += " AND rol=?"; params.append(f_rol)
        if f_nom.strip(): q += " AND (LOWER(nombres) LIKE ? OR LOWER(usuario) LIKE ?)"; pat = f"%{f_nom.strip().lower()}%"; params += [pat, pat]
        df = leer_df(q + " ORDER BY nombres,usuario", params)
        if df.empty: st.info("No se encontraron usuarios con esos filtros."); return
        st.write(f"**{len(df)} usuarios encontrados**"); df_m = df.copy(); df_m["estado"] = df_m["activo"].apply(lambda x: "Activo" if x else "Inactivo")
        df_m["rol_ui"] = df_m.apply(lambda r: "Admin (principal)" if (r["rol"] == "Admin" and r["es_principal"]) else ("Sub Admin" if r["rol"] == "Admin" else r["rol"]), axis=1)
        df_m = df_m[["nombres", "usuario", "rol_ui", "estado", "ultimo_login"]]; df_m.columns = ["Nombres", "Usuario", "Rol", "Estado", "Último Login"]
        st.dataframe(df_m, width='stretch', hide_index=True); st.markdown("---"); st.subheader("Editar un usuario")
        ops = {f"{r['nombres']} ({r['usuario']})": r["id"] for _, r in df.iterrows()}; sel = st.selectbox("Selecciona el usuario a editar", list(ops.keys()))
        if st.button("Ver / Editar usuario seleccionado", width='stretch'): st.session_state["_usuario_editando_activo"] = ops[sel]; st.rerun()
    ue = st.session_state.get("_usuario_editando_activo")
    if ue:
        st.markdown("---"); ok, msg = puede_gestionar_usuario(usuario, ue)
        if not ok: st.warning(msg); st.session_state.pop("_usuario_editando_activo", None)
        else: _usuario_form_editar(ue)
        if st.button("Cancelar edición", key="cancel_edit_activo"): st.session_state.pop("_usuario_editando_activo", None); st.rerun()
def _frag_usuarios_crear():
    usuario = st.session_state["user"]; sp = (usuario.get("es_principal") or 0) == 1; st.subheader("Crear usuario"); aviso = st.session_state.pop("_aviso_usuarios", None)
    if aviso: (st.success if aviso.get("tipo") == "ok" else st.error)(aviso.get("msg", ""))
    c1, c2 = st.columns(2); u, p = c1.text_input("Usuario", key="crear_u_usuario"), c1.text_input("Contraseña", type="password", key="crear_u_pass")
    n, r = c2.text_input("Nombres", key="crear_u_nombres"), c2.selectbox("Rol", ["Admin", "Direccion", "Auxiliar"] if sp else ["Direccion", "Auxiliar"], key="crear_u_rol"); idt = None
    if r == "Auxiliar": t_lbl = st.selectbox("Turno", [x["nombre"] for x in listar_turnos()], key="crear_u_turno"); idt = next((x["id"] for x in listar_turnos() if x["nombre"] == t_lbl), None)
    if confirmar_accion("crear_u", "Crear usuario", "¿Estas seguro de crear este usuario?"):
        if not u or not p or not n: st.error("Completa usuario, contraseña y nombres.")
        elif len(p) < 6: st.error("Minimo 6 caracteres.")
        elif r == "Auxiliar" and not idt: st.error("Selecciona un turno.")
        else:
            un = u.strip().lower()
            with cursor() as (con, cur):
                cur.execute("SELECT 1 FROM usuarios WHERE LOWER(usuario)=?", (un,))
                if cur.fetchone(): st.error("El usuario ya existe.")
                else:
                    try:
                        cur.execute("INSERT INTO usuarios(usuario,password,rol,nombres,turno_asignado,es_principal) VALUES(?,?,?,?,?,0)", (un, hashear_password(p), r, n, idt))
                        auditar(usuario["usuario"], "Creo usuario " + un); _backup_r2(f"tras crear usuario {un}"); st.session_state["_aviso_usuarios"] = {"tipo": "ok", "msg": "Usuario creado y respaldado en R2."}
                        for k in ["crear_u_usuario", "crear_u_pass", "crear_u_nombres", "crear_u_rol", "crear_u_turno"]: st.session_state.pop(k, None)
                        st.rerun()
                    except Exception as e: st.error("Ese usuario ya existe." if "unique" in str(e).lower() else f"Error: {e}")
def _frag_usuarios_asignar():
    usuario = st.session_state["user"]; st.subheader("Asignar secciones a Auxiliares"); st.caption("Cada seccion solo puede estar asignada a un auxiliar.")
    dfa = leer_df("SELECT id,usuario,nombres,turno_asignado FROM usuarios WHERE rol='Auxiliar' AND activo=1 ORDER BY nombres")
    if dfa.empty: st.info("Sin auxiliares."); return
    ops = {f"{r['nombres']} ({r['usuario']})": r["id"] for _, r in dfa.iterrows()}; ida = ops[st.selectbox("Auxiliar", list(ops.keys()), key="asig_aux_sel")]
    ta = _cur_one("SELECT turno_asignado FROM usuarios WHERE id=?", (ida,))
    if not (ta and ta["turno_asignado"]): st.warning("Este auxiliar no tiene turno asignado."); return
    secs = sorted(secciones_por_turno(ta["turno_asignado"]), key=lambda s: (s["grado"], s["nombre"]))
    otros = {r["seccion_id"] for r in _cur_all("SELECT seccion_id FROM auxiliar_secciones WHERE usuario_id!=?", (ida,))}
    asig = {r["seccion_id"] for r in _cur_all("SELECT seccion_id FROM auxiliar_secciones WHERE usuario_id=?", (ida,))}
    with st.form(f"form_asig_{ida}"):
        st.write("Secciones disponibles:")
        sel_s = [s["id"] for s in secs if s["id"] not in otros and st.checkbox(f"{s['grado']} {s['nombre']}", value=s["id"] in asig)]
        guardar = st.form_submit_button("Guardar asignaciones", type="primary")
    if guardar:
        with cursor() as (con, cur):
            cur.execute("DELETE FROM auxiliar_secciones WHERE usuario_id=?", (ida,))
            for sid in sel_s:
                try: cur.execute("INSERT INTO auxiliar_secciones(usuario_id,seccion_id) VALUES(?,?)", (ida, sid))
                except Exception as e:
                    if "unique" in str(e).lower(): st.warning("La seccion ya estaba asignada.")
        auditar(usuario["usuario"], f"Asigno {len(sel_s)} secciones a usuario_id={ida}"); _backup_r2("tras asignar secciones")
        st.session_state["_aviso_usuarios"] = {"tipo": "ok", "msg": "Asignaciones guardadas y respaldadas en R2."}; st.rerun()
def _frag_usuarios_mantenimiento():
    usuario = st.session_state["user"]; st.subheader("Modo mantenimiento")
    if modo_mantenimiento():
        st.error("El sistema esta en MANTENIMIENTO.")
        if confirmar_accion("mant_off", "Desactivar mantenimiento", "¿Estas seguro de desactivar el mantenimiento?"): desactivar_mantenimiento(usuario); st.session_state["_aviso_usuarios"] = {"tipo": "ok", "msg": "Mantenimiento desactivado."}; st.rerun()
    else:
        st.success("El sistema esta operativo."); msg = st.text_input("Mensaje para mostrar (opcional)", key="mant_msg")
        if confirmar_accion("mant_on", "Activar mantenimiento", "¿Estas seguro de activar el mantenimiento?"): activar_mantenimiento(usuario, msg); st.session_state["_aviso_usuarios"] = {"tipo": "ok", "msg": "Mantenimiento activado."}; st.rerun()
def vista_usuarios():
    st.title("Usuarios"); tabs = st.tabs(["Usuarios", "Crear", "Asignar secciones", "Mantenimiento"])
    with tabs[0]: _frag_usuarios_botones()
    with tabs[1]: _frag_usuarios_crear()
    with tabs[2]: _frag_usuarios_asignar()
    with tabs[3]: _frag_usuarios_mantenimiento()
def _frag_importar_excel():
    st.subheader("Cargar alumnos al periodo"); st.info("Columnas: DNI, Nombres, Apellido Paterno, Apellido Materno, Grado, Seccion, Turno, Apoderado, Telefono."); st.caption("Si un DNI ya existe, se reactiva y actualiza.")
    arch = st.file_uploader("Sube el Excel", type=["xlsx", "xls"], key="import_excel_periodo")
    if not arch: return
    df = pd.read_excel(arch); st.write(f"{len(df)} filas detectadas."); cols = list(df.columns)
    with st.form("mapeo_periodo"):
        c1, c2 = st.columns(2)
        m_dni, m_nom, m_pat, m_mat = c1.selectbox("DNI *", cols), c1.selectbox("Nombres *", cols), c1.selectbox("Apellido Paterno *", cols), c1.selectbox("Apellido Materno", [""] + cols)
        m_gra, m_sec, m_tur, m_an, m_at = c2.selectbox("Grado *", cols), c2.selectbox("Seccion *", cols), c2.selectbox("Turno *", cols), c2.selectbox("Nombre Apoderado", [""] + cols), c2.selectbox("Telefono Apoderado", [""] + cols)
        validar = st.form_submit_button("Validar", type="primary")
    if validar:
        val, errs, res = validar_importacion(df, {"dni": m_dni, "nombres": m_nom, "apellido_paterno": m_pat, "apellido_materno": m_mat, "grado": m_gra, "seccion": m_sec, "turno": m_tur, "apoderado_nombre": m_an, "apoderado_telefono": m_at})
        st.session_state["_iv"], st.session_state["_ie"], st.session_state["_ir"] = val, errs, res
    if "_ir" in st.session_state:
        r = st.session_state["_ir"]; c1, c2, c3 = st.columns(3); c1.metric("Total", r["total"]); c2.metric("Validas", r["validas"]); c3.metric("Errores", r["errores"])
        if st.session_state.get("_ie"):
            with st.expander("Errores"): st.dataframe(pd.DataFrame(st.session_state["_ie"]), width='stretch')
        if st.session_state.get("_iv") and confirmar_accion("importar_excel", "Importar validas", "¿Estas seguro de importar los alumnos validos?"):
            with st.spinner("Insertando alumnos y respaldando en la nube..."): ins, reac, errs = insertar_alumnos_validos(st.session_state["_iv"]); _backup_r2("tras importar excel")
            st.toast(f"{ins} importados, {reac} reactivados.")
            if errs: st.warning(f"{len(errs)} errores al insertar")
            for k in ["_iv", "_ie", "_ir"]: st.session_state.pop(k, None)
            time.sleep(1); st.rerun()
def vista_auditoria():
    st.title("Auditoria y Periodos"); usuario, tabs = st.session_state["user"], st.tabs(["Registros", "Periodos", "Cierre de año"])
    with tabs[0]:
        df = obtener_auditoria(500); st.write(f"{len(df)} registros")
        if not df.empty: st.dataframe(df, width='stretch')
    with tabs[1]:
        st.subheader("Crear nuevo periodo")
        with st.form("crear_periodo_form"):
            c1, c2, c3 = st.columns(3); nom, fi, ff = c1.text_input("Nombre del periodo (ej: 2026)"), c2.date_input("Fecha de inicio", ahora().date()), c3.date_input("Fecha de fin", ahora().date() + timedelta(days=270))
            if st.form_submit_button("Crear y Activar Periodo", type="primary"):
                if not nom.strip(): st.error("Ingresa un nombre para el periodo.")
                elif (ff - fi).days < 30: st.error("El periodo debe durar mínimo 1 mes.")
                else:
                    with cursor() as (con, cur):
                        cur.execute("INSERT INTO periodos(nombre,fecha_inicio,fecha_fin,activo,cerrado) VALUES(?,?,?,1,0)", (nom.strip(), to_date(fi), to_date(ff)))
                        nid = cur.lastrowid; cur.execute("UPDATE periodos SET activo=0 WHERE id!=?", (nid,))
                    auditar(usuario["usuario"], f"Creo periodo {nom}", tb="periodos", rid=nid); _backup_r2("tras crear periodo"); st.success(f"Periodo '{nom}' creado y activado con éxito."); time.sleep(1); st.rerun()
        st.markdown("---"); st.subheader("Periodos registrados"); df_info = info_periodo_con_alumnos()
        if df_info.empty: st.info("Aún no hay periodos creados.")
        else: st.dataframe(df_info, width='stretch', hide_index=True)
        st.markdown("---"); st.subheader("Cargar alumnos al periodo activo"); p = obtener_periodo_activo()
        if p:
            st.info(f"Periodo activo: **{p['nombre']}** ({p['fecha_inicio']} - {p['fecha_fin']})")
            (st.success("El periodo ya tiene alumnos cargados.") if periodo_tiene_alumnos(p["id"]) else st.warning("El periodo NO tiene alumnos. Sube el Excel aquí abajo.")); _frag_importar_excel()
        else: st.warning("Primero debes crear un periodo arriba para poder cargar alumnos.")
        st.markdown("---"); st.subheader("Activar otro periodo (solo no cerrados)"); df2 = listar_periodos(); df2 = df2[df2["cerrado"] == 0]
        if not df2.empty:
            ops = {f"{r['nombre']} ({r['fecha_inicio']} - {r['fecha_fin']})" + (" [ACTIVO]" if r["activo"] else ""): r["id"] for _, r in df2.iterrows()}
            sel = st.selectbox("Selecciona el periodo a activar", list(ops.keys()), key="act_periodo_sel")
            if confirmar_accion("activar_periodo", "Activar periodo", "¿Estas seguro de activar este periodo?"): _ok_rerun(*activar_periodo(ops[sel], usuario))
        else: st.info("No hay otros periodos abiertos para activar.")
    with tabs[2]:
        st.subheader("Cierre de año escolar"); st.warning("Al cerrar el periodo se desactivan TODOS los alumnos y se crea uno nuevo."); p = obtener_periodo_activo()
        if not p: st.info("No hay periodo activo."); return
        st.info(f"Periodo activo: {p['nombre']} ({p['fecha_inicio']} - {p['fecha_fin']})"); st.markdown("Reporte resumen del periodo:"); df_rep = reporte_cierre_anual(p["id"])
        if not df_rep.empty: st.dataframe(df_rep, width='stretch')
        st.markdown("---"); st.markdown("**Paso 1: Descargar reporte anual detallado (OBLIGATORIO)**")
        if st.button("Generar y descargar reporte anual", key="btn_desc_anual"):
            hojas = reporte_detallado_por_mes(p["id"])
            if not hojas: st.warning("Sin datos.")
            else: st.download_button("Descargar Excel anual", df_a_xlsx_multilhoja(hojas), f"reporte_anual_{p['nombre']}.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"); st.session_state["_reporte_descargado"] = True; st.toast("Reporte generado.")
        st.markdown("---"); st.markdown("**Paso 2: Cerrar periodo (creara uno nuevo)**"); desc = st.session_state.get("_reporte_descargado", False)
        if not desc: st.info("Debes descargar el reporte anual antes.")
        c1, c2, c3 = st.columns(3); nn, fi, ff = c1.text_input("Nombre nuevo periodo", value=str(ahora().year + 1)), c2.date_input("Inicio nuevo", date(ahora().year + 1, 3, 1)), c3.date_input("Fin nuevo", date(ahora().year + 1, 12, 31))
        conf = st.text_input("Escribe CERRAR para confirmar")
        if confirmar_accion("cerrar_año", "Cerrar año escolar", "¿Estas seguro de cerrar el año escolar?"):
            if not desc: st.error("Primero debes descargar el reporte anual.")
            elif conf.strip() != "CERRAR": st.error("Debes escribir exactamente CERRAR.")
            else:
                ok, msg = cerrar_año_escolar(usuario, p["id"], nn, fi.strftime("%Y-%m-%d"), ff.strftime("%Y-%m-%d"))
                if ok: st.session_state.pop("_reporte_descargado", None); st.success(msg); st.rerun()
                else: st.error(msg)
        st.markdown("---"); st.markdown("Cierres anteriores:"); dfc = listar_cierres_anuales()
        if not dfc.empty: st.dataframe(dfc, width='stretch')
        st.markdown("Periodos cerrados (solo consulta):"); dfp = listar_periodos_cerrados()
        if not dfp.empty: st.dataframe(dfp, width='stretch')
def vista_dias_especiales():
    st.title("Dias especiales"); usuario, tabs = st.session_state["user"], st.tabs(["Crear", "Listar / eliminar"])
    with tabs[0]:
        st.caption("Puedes crear varios eventos para el mismo dia.")
        for k in list(st.session_state.keys()):
            if (k.startswith("dia_sec_") or k.startswith("dia_grado_")) and k not in st.session_state.get("_dia_keys_actuales", set()): del st.session_state[k]
        if "dia_tipo" not in st.session_state: st.session_state["dia_tipo"] = "Evento"
        tipo = st.radio("Tipo", ["Evento", "Feriado"], key="dia_tipo", horizontal=True); c1, c2 = st.columns(2)
        fecha, desc = c1.date_input("Fecha", min_value=ahora().date(), key="dia_fecha"), c1.text_input("Descripcion / Nombre del evento", key="dia_desc")
        if tipo == "Evento":
            turnos_opts = {t["nombre"]: t["id"] for t in listar_turnos()}; t_lbl = c2.selectbox("Turno", list(turnos_opts.keys()), key="dia_turno")
            hora = c2.time_input("Hora entrada", value=datetime.strptime("08:00", "%H:%M").time(), key="dia_hora").strftime("%H:%M")
        else: turnos_opts, t_lbl, hora = {"Ambos": None}, "Ambos", "00:00"; c2.info("Los feriados no tienen horario ni turno.")
        contar_cc = st.checkbox("Contar como CLASES NORMALES (no como evento)", value=False, key="dia_contar_clases") if tipo == "Evento" else False
        alcance = st.radio("Aplica a:", ["Todo el colegio", "Solo algunas secciones"], key="dia_alcance", horizontal=True) if tipo == "Evento" else "Todo el colegio"
        keys_act, sel_secs = set(), []
        if tipo == "Evento" and alcance == "Solo algunas secciones":
            st.markdown("**Alcance del dia especial:**")
            with st.expander("Seleccionar grados y secciones", expanded=True):
                for g in listar_grados():
                    kg = "dia_grado_" + str(g["id"]); keys_act.add(kg); st.checkbox("Todo " + g["nombre"], key=kg)
                    for s in secciones_por_grado(g["id"]):
                        ks = f"dia_sec_{g['id']}_{s['id']}"; keys_act.add(ks)
                        if st.checkbox(f"   {g['nombre']} {s['nombre']}", key=ks): sel_secs.append(s["id"])
        st.session_state["_dia_keys_actuales"] = keys_act
        if confirmar_accion("dia_crear", "Crear evento", "¿Estas seguro de crear este dia especial?"):
            if not desc.strip(): st.error("Descripcion requerida.")
            elif tipo == "Evento" and alcance == "Solo algunas secciones" and not sel_secs: st.error("Selecciona al menos una seccion.")
            else:
                idt, per = turnos_opts.get(t_lbl) if tipo == "Evento" else None, obtener_periodo_activo(); pid = per["id"] if per else None
                with cursor() as (con, cur):
                    cur.execute("INSERT INTO dias_especiales(fecha,descripcion,turno_id,hora_entrada,tipo,periodo_id,contar_como_clases) VALUES(?,?,?,?,?,?,?)", (to_date(fecha), desc.strip(), idt, to_time(hora if tipo == "Evento" else "00:00"), "evento" if tipo == "Evento" else "feriado", pid, 1 if contar_cc else 0))
                    idd = cur.lastrowid
                    for sid in set(sel_secs):
                        try: cur.execute("INSERT INTO dias_especiales_secciones(dia_especial_id,seccion_id) VALUES(?,?)", (idd, sid))
                        except Exception as e:
                            if "unique" not in str(e).lower(): log.warning("dia_sec: %s", e)
                auditar(usuario["usuario"], "Creo dia especial " + desc)
                for k in list(st.session_state.keys()):
                    if k.startswith("dia_sec_") or k.startswith("dia_grado_"): del st.session_state[k]
                st.session_state.pop("_dia_keys_actuales", None); st.session_state["_aviso_usuarios"] = {"tipo": "ok", "msg": "Evento creado."}; st.rerun()
    with tabs[1]:
        df = leer_df("SELECT d.id,d.fecha,d.descripcion,COALESCE(t.nombre,'Ambos') AS turno,d.hora_entrada,d.tipo,d.contar_como_clases,(SELECT GROUP_CONCAT(g.nombre||' '||s.nombre,', ') FROM dias_especiales_secciones ds JOIN secciones s ON ds.seccion_id=s.id JOIN grados g ON s.grado_id=g.id WHERE ds.dia_especial_id=d.id) AS secciones_aplicadas FROM dias_especiales d LEFT JOIN turnos t ON d.turno_id=t.id WHERE d.fecha>=? AND d.activo=1 ORDER BY d.fecha,d.hora_entrada", (to_date(hoy_str()),))
        if df.empty: st.info("Sin dias especiales.")
        else:
            df_d = df.copy(); df_d["contar_como_clases"] = df_d["contar_como_clases"].apply(lambda x: "Clases normales" if x else "Evento"); df_d["secciones_aplicadas"] = df_d["secciones_aplicadas"].fillna("Todo el colegio"); st.dataframe(df_d, width='stretch')
            ops = {f"{r['fecha']} {r['hora_entrada']} - {r['descripcion']}": r["id"] for _, r in df.iterrows()}; sel = st.selectbox("Eliminar", list(ops.keys())); st.warning("Esta accion es irreversible.")
            if confirmar_accion("del_dia", "Eliminar dia especial", "¿Estas seguro de eliminar este dia especial?"):
                escribir("DELETE FROM dias_especiales WHERE id=?", (ops[sel],)); auditar(usuario["usuario"], f"Elimino dia especial id={ops[sel]}"); st.session_state["_aviso_usuarios"] = {"tipo": "ok", "msg": "Dia especial eliminado."}; st.rerun()
def _frag_justificacion_previa(usuario):
    st.subheader("Justificacion previa"); tabs = st.tabs(["Historial global", "Registrar"])
    with tabs[0]: _render_historial_global_jp(usuario)
    with tabs[1]: _render_registrar_jp(usuario)
def _selec_al_modulo(clave, on_click_key, key_boton):
    al_id = st.session_state.get(on_click_key)
    if not al_id:
        idsec = _selector_grado_seccion(clave, "Elige el grado")
        return _selector_alumno_accion(clave, idsec, texto_boton="Seleccionar", key_boton=key_boton, on_click_key=on_click_key) if idsec else None
    al = _get_al(al_id)
    if not al: st.session_state.pop(on_click_key, None); _reset_selector(clave); st.rerun(); return None
    return al
def _render_registrar_jp(usuario):
    al = _selec_al_modulo("jp_sel", "jp_al_sel_id", "jp_sel_btn")
    if not al: return
    bloq = alumno_bloqueado(al["id"])
    if bloq: st.error("Este alumno esta BLOQUEADO: " + (bloq.get("motivo") or ""))
    st.markdown(f"**{_nombre_completo(al)}** | DNI {al['dni']} | {al['grado']} {al['seccion']} | Turno {al['turno']}", unsafe_allow_html=True)
    if al.get("nombre_apoderado"): st.caption("Apoderado: " + al["nombre_apoderado"] + (" - Tel: " + al["telefono_apoderado"] if al.get("telefono_apoderado") else ""))
    if st.button("← Buscar otro alumno", key="jp_volver_buscar"): st.session_state.pop("jp_al_sel_id", None); _reset_selector("jp_sel"); st.rerun()
    df_prev = _safe_df(lambda: leer_df('SELECT id,fecha_objetivo AS "Fecha objetivo",motivo AS Motivo,CASE WHEN aplicada=1 THEN \'Aplicada\' WHEN aplicada=-1 THEN \'Anulada\' ELSE \'Pendiente\' END AS Estado,COALESCE(creado_por,\'\') AS "Creado por" FROM justificaciones_previas WHERE alumno_id=? ORDER BY fecha_objetivo DESC', (al["id"],)))
    if not df_prev.empty: st.markdown("**Justificaciones previas de este alumno**"); st.dataframe(df_prev, width='stretch', hide_index=True)
    else: st.info("Sin justificaciones previas para este alumno.")
    st.markdown("---"); st.markdown("**Registrar nueva justificacion previa (FALTA)**"); hoy = ahora().date()
    with st.form("form_just_prev"):
        c1, c2 = st.columns(2); f_obj, mot = c1.date_input("Fecha objetivo", value=hoy, min_value=hoy, max_value=hoy + timedelta(days=2), key="jp_fecha"), c2.text_area("Motivo (obligatorio)", key="jp_motivo", placeholder="Ej: Cita medica")
        if st.form_submit_button("Registrar justificacion", type="primary"):
            if not mot.strip(): st.error("El motivo es obligatorio.")
            else: _ok_rerun(*crear_justificacion_previa(al["id"], f_obj.strftime("%Y-%m-%d"), FALTA, mot.strip(), usuario))
def _render_historial_global_jp(usuario):
    st.markdown("**Justificaciones previas de HOY / mañana / PASADO mañana**"); hoy_s, pas_s = hoy_str(), (ahora().date() + timedelta(days=2)).strftime("%Y-%m-%d")
    df_vig = _safe_df(lambda: leer_df("SELECT jp.fecha_objetivo AS Fecha,a.dni AS DNI,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno,g.nombre AS Grado,s.nombre AS Seccion,t.nombre AS Turno,jp.motivo AS Motivo,CASE WHEN jp.aplicada=1 THEN 'Aplicada' WHEN jp.aplicada=-1 THEN 'Anulada' ELSE 'Pendiente' END AS Estado FROM justificaciones_previas jp JOIN alumnos a ON jp.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE jp.fecha_objetivo BETWEEN ? AND ? ORDER BY jp.fecha_objetivo,a.apellido_paterno", (to_date(hoy_s), to_date(pas_s))))
    if df_vig.empty: st.info("Sin justificaciones previas para hoy, mañana o pasado mañana.")
    else: st.dataframe(df_vig, width='stretch', hide_index=True)
    st.markdown("---"); st.markdown("**Buscar en todos los tiempos**"); c1, c2 = st.columns([1, 2])
    fe, ft = c1.selectbox("Filtrar por estado", ["Todas", "Pendientes", "Aplicadas", "Anuladas"], key="jp_filtro_estado"), c2.text_input("Buscar por DNI o apellido", key="jp_filtro_texto", placeholder="Ej: 12345678 o Quispe")
    if st.button("🔍 Buscar Justificaciones", type="primary", width='stretch'): st.session_state["_buscar_jp_hist"] = True
    if st.session_state.get("_buscar_jp_hist"):
        if fe == "Todas" and not ft.strip(): st.info("Selecciona un estado o escribe un nombre/DNI para buscar."); return
        q, params = 'SELECT jp.fecha_objetivo AS Fecha,a.dni AS DNI,a.apellido_paterno||\' \'||COALESCE(a.apellido_materno,\'\')||\', \'||a.nombres AS Alumno,g.nombre AS Grado,s.nombre AS Seccion,t.nombre AS Turno,jp.motivo AS Motivo,CASE WHEN jp.aplicada=1 THEN \'Aplicada\' WHEN jp.aplicada=-1 THEN \'Anulada\' ELSE \'Pendiente\' END AS Estado,COALESCE(jp.creado_por,\'\') AS "Creado por" FROM justificaciones_previas jp JOIN alumnos a ON jp.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE 1=1', []
        if fe in ("Pendientes", "Aplicadas", "Anuladas"): q += f" AND jp.aplicada={ {'Pendientes': 0, 'Aplicadas': 1, 'Anuladas': -1}[fe] }"
        if ft.strip(): q += " AND (a.dni LIKE ? OR a.apellido_paterno LIKE ? OR a.apellido_materno LIKE ?)"; pat = "%" + ft.strip() + "%"; params += [pat, pat, pat]
        try: df_all = leer_df(q + " ORDER BY jp.fecha_objetivo DESC,a.apellido_paterno LIMIT 500", params)
        except Exception as e: log.warning("jp todas fallo: %s", e); st.error(f"Error consultando justificaciones: {e}"); df_all = pd.DataFrame()
        if df_all.empty: st.info("Sin justificaciones previas con esos filtros.")
        else: st.write(f"{len(df_all)} justificaciones encontradas"); st.dataframe(df_all, width='stretch', hide_index=True)
def _frag_permisos(usuario):
    st.subheader("Permisos de inasistencia"); st.caption(f"Permisos para dias FUTUROS (desde mañana, maximo {MAX_DIAS_PERMISO} dias)."); tabs = st.tabs(["Historial global", "Registrar"])
    with tabs[0]: _render_historial_global_perm(usuario)
    with tabs[1]: _render_registrar_perm(usuario)
def _render_registrar_perm(usuario):
    al = _selec_al_modulo("perm_sel", "perm_al_sel_id", "perm_sel_btn")
    if not al: return
    bloq = alumno_bloqueado(al["id"])
    if bloq: st.error("Este alumno esta BLOQUEADO: " + (bloq.get("motivo") or ""))
    st.markdown(f"**{_nombre_completo(al)}** | DNI {al['dni']} | {al['grado']} {al['seccion']}", unsafe_allow_html=True)
    if st.button("← Buscar otro alumno", key="perm_volver_buscar"): st.session_state.pop("perm_al_sel_id", None); _reset_selector("perm_sel"); st.rerun()
    df_perm = _safe_df(lambda: leer_df('SELECT id,fecha_inicio AS Inicio,fecha_fin AS Fin,COALESCE(motivo,\'\') AS Motivo,CASE WHEN activo=1 THEN \'Activo\' ELSE \'Inactivo\' END AS Estado,COALESCE(creado_por,\'\') AS "Creado por" FROM permisos WHERE alumno_id=? ORDER BY fecha_inicio DESC', (al["id"],)))
    if not df_perm.empty: st.markdown("**Permisos de este alumno**"); st.dataframe(df_perm, width='stretch', hide_index=True)
    else: st.info("Sin permisos para este alumno.")
    st.markdown("---"); st.markdown("**Registrar nuevo permiso**"); manana = ahora().date() + timedelta(days=1)
    with st.form("form_permiso"):
        c1, c2 = st.columns(2); fi, ff = c1.date_input("Fecha inicio", value=manana, min_value=manana, key="perm_fi"), c2.date_input("Fecha fin", value=manana, min_value=manana, key="perm_ff")
        mot = st.text_area("Motivo (obligatorio)", key="perm_motivo", placeholder="Ej: Viaje familiar")
        if st.form_submit_button("Registrar permiso", type="primary"):
            if not mot.strip(): st.error("El motivo es obligatorio.")
            elif ff < fi: st.error("La fecha fin no puede ser anterior a la fecha inicio.")
            elif (ff - fi).days + 1 > MAX_DIAS_PERMISO: st.error(f"Maximo {MAX_DIAS_PERMISO} dias.")
            else: _ok_rerun(*crear_permiso(al["id"], fi.strftime("%Y-%m-%d"), ff.strftime("%Y-%m-%d"), mot.strip(), usuario))
def _render_historial_global_perm(usuario):
    st.markdown("**Permisos vigentes HOY**"); hs = to_date(hoy_str())
    df_hoy = _safe_df(lambda: leer_df("SELECT p.fecha_inicio AS Inicio,p.fecha_fin AS Fin,a.dni AS DNI,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno,g.nombre AS Grado,s.nombre AS Seccion,t.nombre AS Turno,COALESCE(p.motivo,'') AS Motivo FROM permisos p JOIN alumnos a ON p.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE p.activo=1 AND p.fecha_inicio<=? AND p.fecha_fin>=? ORDER BY a.apellido_paterno", (hs, hs)))
    if df_hoy.empty: st.info("Sin permisos vigentes hoy.")
    else: st.dataframe(df_hoy, width='stretch', hide_index=True)
    st.markdown("---"); st.markdown("**Buscar en todos los tiempos**"); c1, c2 = st.columns([1, 2])
    fe, ft = c1.selectbox("Filtrar por estado", ["Todos", "Activos", "Inactivos"], key="perm_filtro_estado"), c2.text_input("Buscar por DNI o apellido", key="perm_filtro_texto", placeholder="Ej: 12345678")
    if st.button("Buscar Permisos", type="primary", width='stretch'): st.session_state["_buscar_perm_hist"] = True
    if st.session_state.get("_buscar_perm_hist"):
        if fe == "Todos" and not ft.strip(): st.info("Selecciona un estado o escribe un nombre/DNI para buscar."); return
        q, params = "SELECT p.fecha_inicio AS Inicio,p.fecha_fin AS Fin,a.dni AS DNI,a.apellido_paterno||' '||COALESCE(a.apellido_materno,'')||', '||a.nombres AS Alumno,g.nombre AS Grado,s.nombre AS Seccion,t.nombre AS Turno,COALESCE(p.motivo,'') AS Motivo,CASE WHEN p.activo=1 THEN 'Activo' ELSE 'Inactivo' END AS Estado FROM permisos p JOIN alumnos a ON p.alumno_id=a.id JOIN secciones s ON a.seccion_id=s.id JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id WHERE 1=1", []
        if fe == "Activos": q += " AND p.activo=1"
        elif fe == "Inactivos": q += " AND p.activo=0"
        if ft.strip(): q += " AND (a.dni LIKE ? OR a.apellido_paterno LIKE ? OR a.apellido_materno LIKE ?)"; pat = "%" + ft.strip() + "%"; params += [pat, pat, pat]
        try: df_all = leer_df(q + " ORDER BY p.fecha_inicio DESC,a.apellido_paterno LIMIT 500", params)
        except Exception as e: log.warning("perm todas fallo: %s", e); st.error(f"Error consultando permisos: {e}"); df_all = pd.DataFrame()
        if df_all.empty: st.info("Sin permisos con esos filtros.")
        else: st.write(f"{len(df_all)} permisos encontrados"); st.dataframe(df_all, width='stretch', hide_index=True)
def vista_justificaciones_permisos():
    st.title("Justificaciones y Permisos"); u = st.session_state["user"]; t1, t2 = st.tabs(["Justificacion previa", "Permisos"])
    with t1: _frag_justificacion_previa(u)
    with t2: _frag_permisos(u)
def vista_backup():
    import os; st.title("Backup y Respaldo"); usuario, archivo_log = st.session_state["user"], "historial_backups.txt"
    st.subheader("Historial de Resguardos Automáticos"); st.caption("El sistema respalda automáticamente a las 09:00 AM y 03:00 PM (Hora de Perú).")
    if os.path.exists(archivo_log):
        with open(archivo_log, "r") as f: ultimos = f.readlines()[-10:]
        for l in reversed(ultimos): tl = l.strip().replace("✅", "EXITOSO:").replace("❌", "ERROR:"); (st.success if "EXITOSO" in tl else (st.error if "ERROR" in tl else st.info))(tl)
    else: st.warning("Aún no se ha registrado ningún respaldo en este servidor.")
    st.markdown("---"); st.subheader("Acciones de Administrador"); st.warning("Por seguridad, estas acciones están bloqueadas. Ingresa la clave para continuar.")
    if st.text_input("Ingresa la clave de administrador:", type="password", placeholder="Clave secreta...") != "Yarinacocha2026": st.info("Zona bloqueada. El botón de subir y descargar está deshabilitado."); return
    st.success("Clave correcta. Acceso concedido."); st.markdown("---"); c1, c2 = st.columns(2)
    with c1:
        st.markdown("### Forzar Respaldo a R2"); st.caption("Súbelo a la nube si el automático falló.")
        if st.button("Subir Base de Datos a R2 AHORA", type="primary", use_container_width=True):
            with st.spinner("Subiendo..."):
                try: from sync import subir_bd; from db import DB_PATH; subir_bd(DB_PATH); open(archivo_log, "a").write(f"[{ahora().strftime('%Y-%m-%d %H:%M')}] EXITOSO: Backup MANUAL a R2 (por {usuario['usuario']})\n"); st.success("Base de datos subida a R2 correctamente."); time.sleep(1); st.rerun()
                except Exception as e: open(archivo_log, "a").write(f"[{ahora().strftime('%Y-%m-%d %H:%M')}] ERROR: Fallo en backup MANUAL: {e}\n"); st.error(f"Error al subir: {e}")
    with c2:
        st.markdown("### Descargar Copia Local (.db)"); st.caption("Descarga el archivo a tu PC por seguridad.")
        try:
            from db import DB_PATH
            with open(DB_PATH, "rb") as f: st.download_button(label="Descargar asistencia.db", data=f, file_name=f"respaldo_local_{ahora().strftime('%Y%m%d_%H%M')}.db", mime="application/x-sqlite3", use_container_width=True)
        except Exception as e: st.error(f"No se pudo leer el archivo: {e}")
    st.markdown("---"); st.subheader("Restaurar"); st.warning(" La app se reiniciará.")
    if st.button("Buscar"):
        with st.spinner("Buscando..."): from sync import listar_backups_r2; st.session_state["_backups_r2"] = listar_backups_r2()
    if st.session_state.get("_backups_r2") is not None:
        bks = st.session_state["_backups_r2"]
        if not bks: st.info("No se encontraron backups")
        else:
            ops = {f"{b['fecha'].strftime('%Y-%m-%d %H:%M')}": b['key'] for b in bks}; sel = st.selectbox("Selecciona:", list(ops.keys()))
            if confirmar_accion("restaurar_bd", "Restaurar Backup", "¿Estás seguro?"):
                with st.spinner("Descargando y restaurando..."):
                    from sync import descargar_bd_especifica; from db import DB_PATH
                    if descargar_bd_especifica(ops[sel], DB_PATH): st.success("¡Base de datos restaurada con éxito! Reiniciando la app..."); time.sleep(2); st.rerun()
                    else: st.error("Error al restaurar. Revisa los logs.")
    st.markdown("---"); st.subheader("Limpiar Backups Antiguos en R2"); st.caption("Elimina de la nube los respaldos que ya no necesitas para no llenar el almacenamiento.")
    with st.container(border=True):
        m_r2, chk_r2 = st.slider("Eliminar backups de más de (meses):", min_value=3, max_value=24, value=6, key="slider_meses_r2"), st.checkbox("Entiendo que esto borrará los archivos de R2 permanentemente.", key="check_limpiar_r2")
        if st.button("Eliminar Backups Antiguos de R2", type="primary", use_container_width=True, disabled=not chk_r2, key="btn_limpiar_r2"):
            with st.spinner("Buscando y eliminando backups antiguos en R2..."):
                from sync import limpiar_backups_antiguos_r2; bor = limpiar_backups_antiguos_r2(m_r2)
                if bor == -1: st.error("Ocurrió un error al limpiar los backups. Revisa la consola.")
                elif bor == 0: st.info("No se encontraron backups tan antiguos para borrar.")
                else: st.success(f"¡Limpieza exitosa! Se eliminaron {bor} backups antiguos de R2."); time.sleep(1); st.rerun()
def filtros_grado_seccion_nombre(clave, placeholder="Buscar"):
    c1, c2, c3 = st.columns([2, 2, 3]); g = c1.selectbox("Grado", [{"id": None, "nombre": "Todos"}] + listar_grados(), format_func=lambda x: x["nombre"], key=clave + "_g")
    secs = ([{"id": None, "nombre": "Todas"}] + secciones_por_grado(g["id"])) if (g and g["id"]) else [{"id": None, "nombre": "Todas"}]
    s, t = c2.selectbox("Seccion", secs, format_func=lambda x: x["nombre"], key=clave + "_s"), c3.text_input("Buscar", placeholder=placeholder, key=clave + "_t")
    return g["id"] if g else None, s["id"] if (g and g["id"] and s) else None, t.strip()
def vista_login():
    st.markdown("""<style>header[data-testid="stHeader"],[data-testid="stToolbar"],[data-testid="stDecoration"],[data-testid="collapsedControl"],section[data-testid="stSidebar"],#MainMenu,footer,[data-testid="stStatusWidget"],div[class^="viewerBadge"],div[class*="viewerBadge"],a[href*="streamlit.io"],iframe[title="streamlit_app"]{display:none !important;visibility:hidden !important} span[data-testid="stIconMaterial"],span[data-testid="stIconMaterial"] *,.material-symbols-rounded,.material-symbols-rounded *,[class*="material-symbols"],[class*="material-icons"],[class*="MaterialIcon"]{font-family:'Material Symbols Rounded','Material Icons',sans-serif !important;font-weight:normal !important;font-style:normal !important;font-size:24px !important;line-height:1 !important;letter-spacing:normal !important;text-transform:none !important;display:inline-block !important;white-space:nowrap !important;word-wrap:normal !important;direction:ltr !important;-webkit-font-feature-settings:'liga' !important;-webkit-font-smoothing:antialiased !important} .stApp{background-color:#0f172a !important;background-image:radial-gradient(circle at 15% 50%,rgba(232,123,74,.15),transparent 40%),radial-gradient(circle at 85% 30%,rgba(196,86,42,.15),transparent 40%),radial-gradient(circle at 50% 90%,rgba(232,123,74,.10),transparent 40%) !important} @media(prefers-color-scheme:light){.stApp{background-color:#F4F6F9 !important;background-image:radial-gradient(circle at 15% 50%,rgba(232,123,74,.10),transparent 40%),radial-gradient(circle at 85% 30%,rgba(196,86,42,.10),transparent 40%) !important}} .block-container{padding:0 !important;display:flex !important;flex-direction:column !important;justify-content:center !important;min-height:100vh !important;min-height:100dvh !important} @media(max-width:768px){.block-container{justify-content:center !important;padding-top:15vh !important;padding-bottom:0 !important}} div[data-testid="stForm"]{background:rgba(255,255,255,.05) !important;background-color:rgba(255,255,255,.05) !important;backdrop-filter:blur(20px) !important;-webkit-backdrop-filter:blur(20px) !important;border:1px solid rgba(255,255,255,.15) !important;border-radius:24px !important;padding:40px !important;box-shadow:0 30px 60px rgba(0,0,0,.2),inset 0 1px 0 rgba(255,255,255,.2) !important} @media(prefers-color-scheme:light){div[data-testid="stForm"]{background:rgba(255,255,255,.6) !important;background-color:rgba(255,255,255,.6) !important;border:1px solid rgba(255,255,255,.8) !important;box-shadow:0 30px 60px rgba(0,0,0,.05),inset 0 1px 0 rgba(255,255,255,.8) !important}} .glass-title{text-align:center;font-size:32px;font-weight:900;margin-bottom:5px;letter-spacing:-0.5px}.glass-subtitle{text-align:center;font-size:14px;color:rgba(255,255,255,.6);margin-bottom:30px} @media(prefers-color-scheme:light){.glass-subtitle{color:#555}} .stTextInput input{border-radius:12px !important;border:1px solid rgba(255,255,255,.1) !important;padding:14px 16px !important;font-size:15px !important;background:rgba(0,0,0,.2) !important;color:#FFF !important;transition:all .3s ease !important} .stTextInput input::placeholder{color:rgba(255,255,255,.3) !important} @media(prefers-color-scheme:light){.stTextInput input{background:rgba(255,255,255,.8) !important;border:1px solid rgba(0,0,0,.1) !important;color:#111 !important}.stTextInput input::placeholder{color:#999 !important}} .stTextInput input:focus{border-color:#E87B4A !important;box-shadow:0 0 0 3px rgba(232,123,74,.3) !important} div[data-testid="stForm"] label{font-size:12px !important;font-weight:700 !important;text-transform:uppercase !important;letter-spacing:.05em !important;color:rgba(255,255,255,.8) !important;margin-bottom:5px !important} @media(prefers-color-scheme:light){div[data-testid="stForm"] label{color:#333 !important}} div[data-testid="stForm"] .stFormSubmitButton>button{background:linear-gradient(135deg,#E87B4A 0%,#D66535 100%) !important;color:#FFF !important;font-weight:800 !important;font-size:15px !important;padding:14px !important;border-radius:12px !important;border:none !important;margin-top:15px !important;box-shadow:0 8px 20px rgba(232,123,74,.4) !important;transition:all .2s ease !important} div[data-testid="stForm"] .stFormSubmitButton>button:hover{transform:translateY(-2px) !important;box-shadow:0 12px 25px rgba(232,123,74,.6) !important}</style>""", unsafe_allow_html=True)
    _, col_centro, _ = st.columns([1, 1.2, 1])
    with col_centro:
        with st.form("login_form", clear_on_submit=False):
            st.markdown('<div class="glass-title"><span style="color:#111111;" class="txt-asis">asis</span><span style="color:#E87B4A;">yarina</span></div><div class="glass-subtitle">Ingresa tus credenciales</div><style>@media(prefers-color-scheme:dark){.txt-asis{color:#FFFFFF !important}}</style>', unsafe_allow_html=True)
            usuario, password = st.text_input("Usuario", placeholder="Ej: admin"), st.text_input("Contraseña", type="password", placeholder="••••••••")
            if st.form_submit_button("Ingresar al sistema", use_container_width=True):
                datos, err = autenticar(usuario, password)
                if datos: st.session_state["user"] = datos; auditar(datos["usuario"], "Login"); st.query_params["sesion"], st.query_params["ts"] = datos["usuario"], str(int(time.time())); st.rerun()
                else: st.error(err or "Credenciales incorrectas")
def vista_cambio_password_obligatorio():
    usuario = st.session_state["user"]; st.title("Cambio obligatorio de contraseña"); st.warning("Tu cuenta tiene una contraseña temporal.")
    with st.columns([1, 1.2, 1])[1]:
        with st.form("cambio_pwd"): nueva, conf = st.text_input("Nueva contraseña", type="password"), st.text_input("Confirmar", type="password"); ok = st.form_submit_button("Cambiar", type="primary", width='stretch')
        if ok:
            if len(nueva) < 6: st.error("Minimo 6 caracteres.")
            elif nueva != conf: st.error("No coinciden.")
            else:
                nh = hashear_password(nueva); escribir("UPDATE usuarios SET password=?,debe_cambiar_password=0 WHERE id=?", (nh, usuario["id"]))
                st.session_state["user"]["debe_cambiar_password"], st.session_state["user"]["password"] = 0, nh; auditar(usuario["usuario"], "Cambio pwd obligatorio"); st.rerun()
def vista_mi_cuenta():
    st.title("Mi cuenta")
    usuario = st.session_state["user"]
    inicial = (usuario["nombres"] or "?")[0].upper()
    st.markdown(
        f'<div class="perfil-bloque"><div class="perfil-hero" style="margin-bottom:0;">'
        f'<div class="hero-avatar">{inicial}</div>'
        f'<div class="hero-info"><div class="hero-nombre">{usuario["nombres"]}</div>'
        f'<div class="hero-meta">Usuario: {usuario["usuario"]} &nbsp;|&nbsp; Rol: {usuario["rol"]}</div>'
        f'<div class="hero-meta">Ultimo login: {usuario.get("ultimo_login") or "Nunca"}</div>'
        f'</div></div></div>',
        unsafe_allow_html=True,
    )

    if usuario["rol"] == "Auxiliar":
        df_s = leer_df(
            "SELECT g.nombre AS grado,s.nombre AS seccion,t.nombre AS turno "
            "FROM auxiliar_secciones a JOIN secciones s ON a.seccion_id=s.id "
            "JOIN grados g ON s.grado_id=g.id JOIN turnos t ON s.turno_id=t.id "
            "WHERE a.usuario_id=? ORDER BY g.nombre,s.nombre",
            (usuario["id"],),
        )
        st.markdown("---")
        st.subheader("Mis secciones asignadas")
        if df_s.empty:
            st.warning("No tienes secciones asignadas.")
        else:
            st.dataframe(df_s, width="stretch")

    st.markdown("---")
    st.subheader("Mi actividad reciente")
    df_act = leer_df(
        "SELECT accion,fecha FROM auditoria WHERE usuario=? ORDER BY id DESC LIMIT 10",
        (usuario["usuario"],),
    )
    if df_act.empty:
        st.info("Sin actividad.")
    else:
        st.dataframe(df_act, width="stretch")

    st.markdown("---")
    st.subheader("Cambiar contraseña")
    with st.form("cambiar_mi_pwd"):
        act = st.text_input("Contraseña actual", type="password")
        nue = st.text_input("Nueva contraseña", type="password")
        conf = st.text_input("Confirmar nueva contraseña", type="password")
        if st.form_submit_button("Cambiar contraseña", type="primary"):
            if not verificar_password(act, usuario["password"]):
                st.error("Contraseña actual incorrecta.")
            elif len(nue) < 6:
                st.error("Minimo 6 caracteres.")
            elif nue != conf:
                st.error("No coinciden.")
            else:
                nh = hashear_password(nue)
                escribir("UPDATE usuarios SET password=? WHERE id=?", (nh, usuario["id"]))
                st.session_state["user"]["password"] = nh
                auditar(usuario["usuario"], "Cambio su contraseña")
                st.success("Contraseña actualizada.")

    st.markdown("---")
    if st.button("Cerrar sesion"):
        cerrar_sesion()
        st.rerun()
def obtener_opciones_por_rol(usuario):
    return {"Admin": ["Puerta", "Bloqueados", "Panel Direccion", "Reportes", "Alumnos", "Grados y Secciones", "Carnets", "Dias especiales", "Ventanas", "Justificaciones y Permisos", "Mantenimiento Datos", "Usuarios", "Backup", "Auditoria", "Mi cuenta"], "Direccion": ["Panel Direccion", "Bloqueados", "Reportes", "Alumnos", "Carnets", "Dias especiales", "Justificaciones y Permisos", "Mi cuenta"], "Auxiliar": ["Puerta", "Bloqueados", "Justificaciones y Permisos", "Reportes", "Mi cuenta"]}.get(usuario["rol"], ["Mi cuenta"])
RUTAS = {"Puerta": vista_puerta, "Bloqueados": vista_bloqueados, "Panel Direccion": vista_panel_direccion, "Reportes": vista_reportes, "Alumnos": vista_alumnos, "Grados y Secciones": vista_grados_secciones, "Carnets": vista_carnets, "Dias especiales": vista_dias_especiales, "Ventanas": vista_ventanas, "Usuarios": vista_usuarios, "Backup": vista_backup, "Auditoria": vista_auditoria, "Mi cuenta": vista_mi_cuenta, "Justificaciones y Permisos": vista_justificaciones_permisos, "Mantenimiento Datos": vista_mantenimiento_datos}
def vista_inicio(usuario):
    st.title(f"¡Hola, {usuario['nombres']}!"); st.markdown("### ¿A dónde quieres ir hoy?"); ops = [op for op in obtener_opciones_por_rol(usuario) if op not in ("Inicio", "Mi cuenta")]
    st.markdown('<div class="tarjeta-menu">', unsafe_allow_html=True); cols = st.columns(min(len(ops), 3))
    for i, op in enumerate(ops):
        if cols[i % 3].button(op, key=f"btn_inicio_{op}", use_container_width=True): st.session_state["menu"] = op; st.rerun()
    st.markdown('</div>', unsafe_allow_html=True)
def menu_lateral():
    usuario = st.session_state["user"]; rol, ops = usuario["rol"], obtener_opciones_por_rol(usuario)
    with st.sidebar:
        st.markdown(f'<div class="encabezado-sidebar">  <div class="nombre">{(usuario["nombres"] or "?")[0].upper()}. {usuario["nombres"]}</div>  <div class="rol">{rol}</div></div>', unsafe_allow_html=True)
        if "menu" not in st.session_state or st.session_state["menu"] not in ops: st.session_state["menu"] = ops[0]
        op = st.radio("Menu", ops, key="menu", label_visibility="collapsed"); st.markdown("---")
        if st.button("Cerrar sesion", use_container_width=True): cerrar_sesion(); st.rerun()
    return op
def _enrutar(op, usuario):
    v = RUTAS.get(op)
    if not v: st.warning("Vista no disponible."); return
    if op not in obtener_opciones_por_rol(usuario): st.error("Sin permisos."); auditar(usuario["usuario"], "Intento acceso no autorizado a " + op); return
    if op != "Reportes": st.session_state.pop("_rep_iniciado", None)
    if op != "Puerta": st.session_state["_qr_mount_id"] = st.session_state.get("_qr_mount_id", 0) + 1
    op_ant = st.session_state.get("_menu_anterior")
    if op_ant and op_ant != op:
        for k in ("perfil_alumno_id", "_perfil_ultimo_id", "carn_ver_seccion", "carn_grado_sel", "carn_sel_alumnos", "incidencia_ver_id"): st.session_state.pop(k, None)
    st.session_state["_menu_anterior"] = op; v()
def _control_faltas():
    ult, t = st.session_state.get("_ultimo_control_faltas"), time.time()
    if ult and (t - ult) < 300: return
    st.session_state["_ultimo_control_faltas"] = t
    try: procesar_faltas_parciales()
    except Exception as e: log.warning(f"No se pudieron procesar faltas al cierre: {e}")
def _verificar_backup_por_tiempo():
    try:
        from sync import _get_r2_client, subir_bd; from db import DB_PATH; from datetime import datetime, timezone, timedelta; import os
        s3 = _get_r2_client()
        try: mtime_r2 = s3.head_object(Bucket="asisyarina", Key="asistencia.db")["LastModified"].timestamp()
        except Exception: mtime_r2 = 0
        if time.time() - mtime_r2 > (4 * 3600):
            log.info("Pasaron más de 4 horas desde el último backup en R2. Iniciando...")
            def tarea_backup():
                try: subir_bd(DB_PATH); log.info("Backup automático por tiempo completado.")
                except Exception as e: log.error(f"Fallo backup automático: {e}")
            threading.Thread(target=tarea_backup, daemon=True).start()
    except Exception as e: log.warning(f"Error verificando backup automático: {e}")
def aplicar_estilos():
    css_p = Path(__file__).resolve().parent / "styles.css"
    if css_p.exists():
        try:
            with open(css_p, "r", encoding="utf-8") as f: st.markdown(f"<style>{f.read()}</style>", unsafe_allow_html=True)
        except Exception as e: log.error(f"No se pudo cargar styles.css: {e}")
    else: log.warning("styles.css no encontrado, usando estilos por defecto")
def main():
    st.set_page_config(page_title="Asistencia I.E. Yarinacocha", page_icon="escudo.png", layout="wide", initial_sidebar_state="expanded")
    try:
        inicializar_bd(); aplicar_estilos(); _verificar_backup_por_tiempo()
        if not st.session_state.get("user"):
            token, ts_str = st.query_params.get("sesion"), st.query_params.get("ts")
            if token and ts_str:
                try:
                    ahora_ts = int(time.time())
                    if ahora_ts - int(ts_str) > 300: st.query_params.clear(); st.warning("Sesión expirada por inactividad. Vuelve a ingresar.")
                    else:
                        f = _cur_one("SELECT * FROM usuarios WHERE usuario=? AND activo=1", (token,))
                        if f: u = dict(f); u["bloqueado_hasta"] = fmt_ts(u.get("bloqueado_hasta")); st.session_state["user"] = u; st.query_params["ts"] = str(ahora_ts)
                except Exception: st.query_params.clear()
        if not st.session_state.get("user"): st.query_params.clear(); vista_login(); return
        if not _verificar_admin_activo(): st.error("No hay Admin activo en el sistema."); st.info("Contacta al desarrollador para restaurar el acceso."); st.stop()
        if st.session_state["user"].get("debe_cambiar_password"): vista_cambio_password_obligatorio(); return
        if modo_mantenimiento() and st.session_state["user"]["rol"] != "Admin": vista_mantenimiento(); return
        if sistema_bloqueado():
            st.warning("El sistema no esta configurado. No hay periodo activo con alumnos cargados.")
            if st.session_state["user"]["rol"] == "Admin": st.info("Ve a Auditoria -> Periodos para crear un periodo y subir el Excel de alumnos."); st.session_state["menu"] = "Auditoria"; _enrutar("Auditoria", st.session_state["user"])
            else: st.info("Contacta al Administrador.")
            return
        op = menu_lateral()
        if op: _enrutar(op, st.session_state["user"])
    except Exception as e: st.error(f"Error inesperado: {e}"); log.exception("Error en main")
if __name__ == "__main__": main()
