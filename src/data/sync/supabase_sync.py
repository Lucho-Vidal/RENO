"""Motor de sincronización híbrida hacia Supabase bajo tablas reno_*."""

from __future__ import annotations

import json
import logging
import re
import threading
import urllib.parse
from datetime import datetime
from typing import Any

from ...core.config import cargar_configuracion_app, sanitizar_url_supabase
from ...core.proxy import ejecutar_request_supabase
from ..database import DatabaseManager
from .outbox_queue import OutboxQueue

logger = logging.getLogger("reno.data.sync")


def normalizar_valor_fecha(valor: Any) -> str | None:
    if valor is None:
        return None
    s = str(valor).strip()
    if s in ("", "-", "None", "null", "undefined"):
        return None
    s_limpio = re.sub(r"[^\d/-]", "", s)
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})$", s_limpio)
    if m:
        dia, mes, anio = m.group(1).zfill(2), m.group(2).zfill(2), m.group(3)
        return f"{anio}-{mes}-{dia}"
    m_iso = re.match(r"^(\d{4})[/-](\d{1,2})[/-](\d{1,2})", s_limpio)
    if m_iso:
        anio, mes, dia = m_iso.group(1), m_iso.group(2).zfill(2), m_iso.group(3).zfill(2)
        return f"{anio}-{mes}-{dia}"
    return None


def normalizar_valor_timestamp(valor: Any) -> str | None:
    if valor is None:
        return None
    s = str(valor).strip()
    if s in ("", "-", "None", "null", "undefined"):
        return None
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{4})(?:\s+(\d{1,2}:\d{1,2}(?::\d{1,2})?))?$", s)
    if m:
        dia, mes, anio = m.group(1).zfill(2), m.group(2).zfill(2), m.group(3)
        hora = m.group(4) or "00:00:00"
        if len(hora) == 5:
            hora += ":00"
        return f"{anio}-{mes}-{dia}T{hora}"
    return s


sanitizar_supabase_url = sanitizar_url_supabase


def ejecutar_request_http(
    config: dict[str, Any],
    url: str,
    method: str = "GET",
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout_sec: int = 15,
) -> tuple[int, bytes, dict[str, str]]:
    """Ejecuta una petición HTTP respetando la configuración de proxy corporativo multi-tier."""
    return ejecutar_request_supabase(
        config=config,
        url=url,
        method=method,
        data=data,
        headers=headers,
        timeout_sec=timeout_sec,
    )


class SupabaseSyncEngine:
    """Motor de push (lotes de outbox) y pull (resolución de colisiones)."""

    def __init__(
        self,
        db: DatabaseManager,
        outbox: OutboxQueue | None = None,
        supabase_url: str | None = None,
        supabase_key: str | None = None,
    ) -> None:
        self.db = db
        self.outbox = outbox if isinstance(outbox, OutboxQueue) else OutboxQueue(db)
        self.supabase_url = supabase_url
        self.supabase_key = supabase_key
        self._lock = threading.Lock()

    def sincronizar_completo(
        self,
        modo_anillo: bool = False,
        propagar_a_canal_opuesto: bool = False,
    ) -> tuple[int, int]:
        """Ejecuta ciclo completo de sincronización (push + pull)."""
        return self.sincronizar(
            solo_push=False,
            solo_pull=False,
            modo_anillo=modo_anillo,
            propagar_a_canal_opuesto=propagar_a_canal_opuesto,
        )

    def sincronizar(
        self,
        solo_push: bool = False,
        solo_pull: bool = False,
        modo_anillo: bool = False,
        propagar_a_canal_opuesto: bool = False,
    ) -> tuple[int, int]:
        if not self._lock.acquire(blocking=False):
            return 0, 0
        try:
            return self._ejecutar_sync(
                solo_push=solo_push,
                solo_pull=solo_pull,
                modo_anillo=modo_anillo,
                propagar_a_canal_opuesto=propagar_a_canal_opuesto,
            )
        finally:
            self._lock.release()

    def vaciar_tablas_remotas(self) -> int:
        """Elimina todos los registros de las tablas reno_* en Supabase en orden seguro."""
        cfg = cargar_configuracion_app()
        url_base = sanitizar_supabase_url(self.supabase_url or cfg.get("supabase_url"))
        anon_key = (self.supabase_key or cfg.get("supabase_anon_key") or "").strip()
        if not url_base or not anon_key:
            raise ValueError("Credenciales de Supabase no configuradas.")

        from ...core.proxy import construir_headers_supabase
        headers = construir_headers_supabase(anon_key)

        tablas_a_vaciar = [
            ("reno_auditoria", "id=gte.0"),
            ("reno_ordenamiento_tramos", "id=gte.0"),
            ("reno_ordenamientos", "id=gte.0"),
            ("reno_tren_enlaces", "id=gte.0"),
            ("reno_tren_paradas", "id=gte.0"),
            ("reno_ciclo_jornadas", "id=gte.0"),
            ("reno_cambios_turno", "id=gte.0"),
            ("reno_novedad_reemplazos", "id=gte.0"),
            ("reno_novedades", "id=gte.0"),
            ("reno_empleados", "id=gte.0"),
            ("reno_personal_estacion", "id=gte.0"),
            ("reno_destinatarios_ordenamiento", "id=gte.0"),
            ("reno_destinatarios_informe", "id=gte.0"),
            ("reno_tipos_novedad", "id=gte.0"),
            ("reno_usuarios", "id=gte.0"),
            ("reno_roles", "id=gte.0"),
            ("reno_dotaciones", "id=gte.0"),
        ]

        vaciadas = 0
        for tabla, filtro in tablas_a_vaciar:
            endpoint = f"{url_base}/rest/v1/{tabla}?{filtro}"
            try:
                status, body, _ = ejecutar_request_http(cfg, endpoint, method="DELETE", headers=headers, timeout_sec=15)
                if 200 <= status < 300 or status == 404:
                    vaciadas += 1
                else:
                    logger.warning("Fallo al vaciar %s: status %s %s", tabla, status, body.decode("utf-8", "ignore"))
            except Exception as ex:
                logger.warning("Excepción al vaciar %s: %s", tabla, ex)
        return vaciadas

    def _ejecutar_sync(
        self,
        solo_push: bool = False,
        solo_pull: bool = False,
        modo_anillo: bool = False,
        propagar_a_canal_opuesto: bool = False,
    ) -> tuple[int, int]:
        cfg = cargar_configuracion_app()
        url_base = sanitizar_supabase_url(self.supabase_url or cfg.get("supabase_url"))
        anon_key = (self.supabase_key or cfg.get("supabase_anon_key") or "").strip()
        if not url_base or not anon_key:
            raise ValueError("Credenciales de Supabase no configuradas.")

        from ...core.proxy import construir_headers_supabase

        headers_base = construir_headers_supabase(
            anon_key,
            {
                "Content-Type": "application/json",
                "Prefer": "return=minimal",
            },
        )

        enviados = 0
        recibidos = 0

        # --- 1. PUSH DE OUTBOX ---
        if not solo_pull:
            iteracion = 0
            while iteracion < 100:
                iteracion += 1
                pendientes = self.outbox.obtener_pendientes(
                    limite=200,
                    canal="supabase" if modo_anillo else None,
                )
                if not pendientes:
                    break

                por_tabla: dict[str, list[Any]] = {}
                for item in pendientes:
                    por_tabla.setdefault(item.tabla, []).append(item)

                # Mapeo tabla local -> tabla remota prefijada y su primary key
                pks_map = {
                    "dotaciones": ("reno_dotaciones", "nombre"),
                    "tipos_novedad": ("reno_tipos_novedad", "nombre"),
                    "personal_estacion": ("reno_personal_estacion", "nombre"),
                    "destinatarios_informe": ("reno_destinatarios_informe", "email"),
                    "destinatarios_ordenamiento": ("reno_destinatarios_ordenamiento", "email"),
                    "roles": ("reno_roles", "nombre"),
                    "usuarios": ("reno_usuarios", "username"),
                    "empleados": ("reno_empleados", "legajo"),
                    "novedades": ("reno_novedades", "id"),
                    "novedad_reemplazos": ("reno_novedad_reemplazos", "id"),
                    "cambios_turno": ("reno_cambios_turno", "id"),
                    "ciclo_jornadas": ("reno_ciclo_jornadas", "legajo,fecha"),
                    "tren_paradas": ("reno_tren_paradas", "id"),
                    "tren_enlaces": ("reno_tren_enlaces", "nro_tren,itinerario,regimen"),
                    "ordenamientos": ("reno_ordenamientos", "id"),
                    "ordenamiento_tramos": ("reno_ordenamiento_tramos", "id"),
                    "auditoria": ("reno_auditoria", "id"),
                }

                orden_tablas = [
                    "dotaciones", "tipos_novedad", "personal_estacion", "destinatarios_informe",
                    "destinatarios_ordenamiento",
                    "roles", "usuarios", "empleados", "novedades", "novedad_reemplazos",
                    "cambios_turno", "ciclo_jornadas", "tren_paradas", "tren_enlaces", "ordenamientos",
                    "ordenamiento_tramos", "auditoria"
                ]

                ids_a_eliminar = []
                registros_sincronizados: list[tuple[str, str]] = []

                # Descartar para el canal Supabase tablas locales/SMB sin equivalente en pks_map
                # para evitar que bloqueen la cola sync_outbox indefinidamente.
                tablas_sin_supabase: list[str] = []
                for t_extra, items_extra in por_tabla.items():
                    if t_extra not in pks_map:
                        tablas_sin_supabase.append(f"{t_extra}({len(items_extra)})")
                        for it_ex in items_extra:
                            ids_a_eliminar.append(it_ex.id)
                if tablas_sin_supabase:
                    logger.info(
                        "Omitiendo en canal Supabase tablas sin tabla remota mapeada: %s",
                        ", ".join(tablas_sin_supabase),
                    )

                for t in orden_tablas:
                    if t not in por_tabla:
                        continue
                    remota_info = pks_map.get(t)
                    if not remota_info:
                        continue
                    tabla_remota, pk_col = remota_info
                    items_de_tabla = por_tabla[t]

                    items_delete = [it for it in items_de_tabla if it.operacion == "DELETE"]
                    items_upsert = [it for it in items_de_tabla if it.operacion != "DELETE"]

                    # 1. Operaciones DELETE (en lote para PK simple; individual si falla o PK compuesta)
                    if items_delete:
                        pendientes_del_ind: list[Any] = []
                        if "," not in pk_col and len(items_delete) > 1:
                            for idx_chunk in range(0, len(items_delete), 100):
                                chunk = items_delete[idx_chunk : idx_chunk + 100]
                                vals_in: list[str] = []
                                for it_d in chunk:
                                    raw_v = str(it_d.registro_pk)
                                    if any(ch in raw_v for ch in (",", "(", ")", '"', " ")):
                                        raw_v = '"' + raw_v.replace('"', '\\"') + '"'
                                    vals_in.append(urllib.parse.quote(raw_v, safe=""))
                                endpoint_del_batch = f"{url_base}/rest/v1/{tabla_remota}?{pk_col}=in.({','.join(vals_in)})"
                                try:
                                    status_del, body_del, _ = ejecutar_request_http(
                                        config=cfg,
                                        url=endpoint_del_batch,
                                        method="DELETE",
                                        headers=headers_base,
                                        timeout_sec=15,
                                    )
                                    if 200 <= status_del < 300 or status_del == 404:
                                        for it_d in chunk:
                                            ids_a_eliminar.append(it_d.id)
                                        enviados += len(chunk)
                                    else:
                                        logger.warning(
                                            "Eliminación en lote de %s falló (status %s): %s. Reintentando individualmente...",
                                            t,
                                            status_del,
                                            body_del.decode("utf-8", "ignore"),
                                        )
                                        pendientes_del_ind.extend(chunk)
                                except (ConnectionError, TimeoutError, OSError) as ex_net:
                                    if ids_a_eliminar:
                                        if modo_anillo:
                                            self.outbox.marcar_entregado_canal(ids_a_eliminar, "supabase")
                                        else:
                                            self.outbox.eliminar_procesados(ids_a_eliminar)
                                    raise ex_net
                                except Exception as ex_del:
                                    logger.warning("Error en eliminación en lote de %s: %s", t, ex_del)
                                    pendientes_del_ind.extend(chunk)
                        else:
                            pendientes_del_ind = items_delete

                        for item in pendientes_del_ind:
                            if "," in pk_col and "_" in str(item.registro_pk):
                                pk_cols = [c.strip() for c in pk_col.split(",")]
                                pk_vals = str(item.registro_pk).split("_", len(pk_cols) - 1)
                                filtro_del = "&".join(
                                    f"{c}=eq.{urllib.parse.quote(str(v), safe='')}"
                                    for c, v in zip(pk_cols, pk_vals)
                                )
                            else:
                                filtro_del = f"{pk_col}=eq.{urllib.parse.quote(str(item.registro_pk), safe='')}"
                            endpoint_del = f"{url_base}/rest/v1/{tabla_remota}?{filtro_del}"
                            try:
                                status_del, body_del, _ = ejecutar_request_http(
                                    config=cfg,
                                    url=endpoint_del,
                                    method="DELETE",
                                    headers=headers_base,
                                    timeout_sec=15,
                                )
                                if 200 <= status_del < 300 or status_del == 404:
                                    ids_a_eliminar.append(item.id)
                                    enviados += 1
                                else:
                                    self.outbox.registrar_fallo(item.id, body_del.decode("utf-8", "ignore"))
                            except (ConnectionError, TimeoutError, OSError) as ex_net:
                                if ids_a_eliminar:
                                    if modo_anillo:
                                        self.outbox.marcar_entregado_canal(ids_a_eliminar, "supabase")
                                    else:
                                        self.outbox.eliminar_procesados(ids_a_eliminar)
                                raise ex_net
                            except Exception as ex_del:
                                self.outbox.registrar_fallo(item.id, str(ex_del))

                    items_validos: list[tuple[int, str, dict[str, Any]]] = []
                    for item in items_upsert:
                        # 2. Operaciones INSERT / UPDATE / UPSERT
                        try:
                            p = json.loads(item.payload_json) if item.payload_json else {}
                        except Exception:
                            p = {}

                        # Sanitización específica: novedad_reemplazos con formato legado {"reemplazos": []}
                        if t == "novedad_reemplazos" and ("reemplazos" in p or "id" not in p):
                            try:
                                with self.db.read_connection() as conn:
                                    row_local = conn.execute("SELECT * FROM novedad_reemplazos WHERE id = ?;", (item.registro_pk,)).fetchone()
                                    if row_local:
                                        p = dict(row_local)
                                    else:
                                        logger.info("Descartando outbox huérfano en novedad_reemplazos id=%s", item.registro_pk)
                                        ids_a_eliminar.append(item.id)
                                        continue
                            except Exception:
                                ids_a_eliminar.append(item.id)
                                continue

                        # Verificación de clave primaria requerida para PostgREST upsert
                        cols_pk = [c.strip() for c in pk_col.split(",") if c.strip()]
                        faltan_pks = [c for c in cols_pk if c not in p or p[c] is None]
                        if faltan_pks:
                            try:
                                with self.db.read_connection() as conn:
                                    pk_check_col = cols_pk[0]
                                    row_local = conn.execute(f"SELECT * FROM {t} WHERE {pk_check_col} = ?;", (item.registro_pk,)).fetchone()
                                    if row_local:
                                        p = dict(row_local)
                            except Exception:
                                pass

                        faltan_pks_post = [c for c in cols_pk if c not in p or p[c] is None]
                        if faltan_pks_post:
                            logger.warning("Descartando outbox con payload inválido en %s id=%s (falta %s)", t, item.registro_pk, faltan_pks_post)
                            ids_a_eliminar.append(item.id)
                            continue

                        p_limpio = dict(p)
                        p_limpio.pop("sync_status", None)
                        p_limpio.pop("tramos_count", None)

                        # En tablas donde la clave remota de conflicto no es id (nombre, username, legajo+fecha, etc.), evitar colisiones de pkey
                        if t in ("tipos_novedad", "roles", "usuarios", "ciclo_jornadas", "tren_enlaces"):
                            p_limpio.pop("id", None)

                        for col_f in (
                            "fecha_inicio",
                            "fecha_fin",
                            "fecha_cambio",
                            "fecha",
                            "fecha_emision",
                            "fecha_conocimiento",
                            "fecha_vigencia",
                            "fecha_desde",
                            "fecha_hasta",
                        ):
                            if col_f in p_limpio:
                                p_limpio[col_f] = normalizar_valor_fecha(p_limpio[col_f])

                        for col_ts in (
                            "registrado_en",
                            "creado_en",
                            "actualizado_en",
                            "created_at",
                            "updated_at",
                            "deleted_at",
                            "ultimo_ingreso",
                            "password_cambiado_en",
                        ):
                            if col_ts in p_limpio:
                                p_limpio[col_ts] = normalizar_valor_timestamp(p_limpio[col_ts])

                        if t == "auditoria":
                            for jcol in ("datos_anteriores", "datos_nuevos"):
                                if p_limpio.get(jcol) and isinstance(p_limpio[jcol], str):
                                    try:
                                        p_limpio[jcol] = json.loads(p_limpio[jcol])
                                    except Exception:
                                        p_limpio[jcol] = {"raw": p_limpio[jcol]}

                        if "created_at" in p_limpio and not p_limpio["created_at"]:
                            p_limpio["created_at"] = p_limpio.get("registrado_en") or p_limpio.get("creado_en") or datetime.now().isoformat()
                        if "updated_at" in p_limpio and not p_limpio["updated_at"]:
                            p_limpio["updated_at"] = p_limpio.get("created_at") or datetime.now().isoformat()
                        items_validos.append((item.id, item.registro_pk, p_limpio))

                    if not items_validos:
                        continue

                    # Determinar si todos los payloads tienen exactamente las mismas columnas (requisito PostgREST para lotes)
                    key_signatures = {frozenset(pl.keys()) for _, _, pl in items_validos}
                    mismo_esquema = len(key_signatures) == 1

                    # Auditoría es append-only en Supabase (sin política UPDATE RLS):
                    # usar ignore-duplicates (ON CONFLICT DO NOTHING) para evitar error 42501.
                    prefer_upsert = (
                        "resolution=ignore-duplicates,return=minimal"
                        if t == "auditoria"
                        else "resolution=merge-duplicates,return=minimal"
                    )

                    exito_batch = False
                    if mismo_esquema and len(items_validos) > 1:
                        endpoint = f"{url_base}/rest/v1/{tabla_remota}?on_conflict={pk_col}"
                        batch_payload = [pl for _, _, pl in items_validos]
                        data_bytes = json.dumps(batch_payload, ensure_ascii=False).encode("utf-8")
                        req_hdrs = dict(headers_base)
                        req_hdrs["Prefer"] = prefer_upsert

                        try:
                            status, body, _ = ejecutar_request_http(
                                config=cfg,
                                url=endpoint,
                                method="POST",
                                data=data_bytes,
                                headers=req_hdrs,
                                timeout_sec=15,
                            )
                            if 200 <= status < 300:
                                for outbox_id, reg_pk, _ in items_validos:
                                    ids_a_eliminar.append(outbox_id)
                                    registros_sincronizados.append((t, reg_pk))
                                enviados += len(items_validos)
                                exito_batch = True
                            else:
                                logger.warning(
                                    "Envío en lote de %s falló (status %s): %s. Reintentando individualmente...",
                                    t, status, body.decode("utf-8", "ignore")
                                )
                        except (ConnectionError, TimeoutError, OSError) as ex_net:
                            if ids_a_eliminar:
                                if modo_anillo:
                                    self.outbox.marcar_entregado_canal(ids_a_eliminar, "supabase")
                                else:
                                    self.outbox.eliminar_procesados(ids_a_eliminar)
                            raise ex_net
                        except Exception as ex:
                            logger.warning("Error en petición de lote %s: %s. Reintentando individualmente...", t, ex)

                    # Si no se pudo en lote o los esquemas difieren, enviar individualmente
                    if not exito_batch:
                        for outbox_id, reg_pk, pl in items_validos:
                            item_endpoint = f"{url_base}/rest/v1/{tabla_remota}?on_conflict={pk_col}"
                            item_bytes = json.dumps([pl], ensure_ascii=False).encode("utf-8")
                            req_hdrs = dict(headers_base)
                            req_hdrs["Prefer"] = prefer_upsert

                            try:
                                status, body, _ = ejecutar_request_http(
                                    config=cfg,
                                    url=item_endpoint,
                                    method="POST",
                                    data=item_bytes,
                                    headers=req_hdrs,
                                    timeout_sec=15,
                                )
                                if 200 <= status < 300:
                                    ids_a_eliminar.append(outbox_id)
                                    registros_sincronizados.append((t, reg_pk))
                                    enviados += 1
                                else:
                                    msg_err = body.decode("utf-8", "ignore")
                                    self.outbox.registrar_fallo(outbox_id, msg_err)
                            except (ConnectionError, TimeoutError, OSError) as ex_net:
                                if ids_a_eliminar:
                                    if modo_anillo:
                                        self.outbox.marcar_entregado_canal(ids_a_eliminar, "supabase")
                                    else:
                                        self.outbox.eliminar_procesados(ids_a_eliminar)
                                raise ex_net
                            except Exception as ex:
                                self.outbox.registrar_fallo(outbox_id, str(ex))

                if modo_anillo:
                    self.outbox.marcar_entregado_canal(ids_a_eliminar, "supabase")
                else:
                    self.outbox.eliminar_procesados(ids_a_eliminar)

                if not ids_a_eliminar:
                    # Si no hubo progreso en esta tanda, detener para evitar bucle
                    break

                # Marcar sync_status local como synced
                if registros_sincronizados:
                    try:
                        with self.db.write_transaction() as conn:
                            for tab, r_pk in registros_sincronizados:
                                rem_info = pks_map.get(tab)
                                if rem_info:
                                    pk_spec = rem_info[1]
                                    try:
                                        if "," in pk_spec and "_" in str(r_pk):
                                            pk_cols = [c.strip() for c in pk_spec.split(",")]
                                            pk_vals = str(r_pk).split("_", len(pk_cols) - 1)
                                            where_sql = " AND ".join(f"{c} = ?" for c in pk_cols)
                                            conn.execute(
                                                f"UPDATE {tab} SET sync_status = 'synced' WHERE {where_sql};",
                                                tuple(pk_vals),
                                            )
                                        else:
                                            pk_f = pk_spec.strip()
                                            conn.execute(f"UPDATE {tab} SET sync_status = 'synced' WHERE {pk_f} = ?;", (r_pk,))
                                    except Exception:
                                        pass
                    except Exception as ex_sync_local:
                        logger.debug("No se pudo actualizar sync_status local: %s", ex_sync_local)

        # --- 2. PULL INCREMENTAL + ANTI-COLISIÓN ---
        if not solo_push:
            tablas_pull = [
                ("reno_dotaciones", "dotaciones", "nombre"),
                ("reno_tipos_novedad", "tipos_novedad", "nombre"),
                ("reno_personal_estacion", "personal_estacion", "nombre"),
                ("reno_destinatarios_informe", "destinatarios_informe", "email"),
                ("reno_destinatarios_ordenamiento", "destinatarios_ordenamiento", "email"),
                ("reno_empleados", "empleados", "legajo"),
                ("reno_novedades", "novedades", "id"),
                ("reno_novedad_reemplazos", "novedad_reemplazos", "id"),
                ("reno_cambios_turno", "cambios_turno", "id"),
                ("reno_ciclo_jornadas", "ciclo_jornadas", "legajo,fecha"),
                ("reno_tren_enlaces", "tren_enlaces", "nro_tren,itinerario,regimen"),
            ]

            errores_pull = 0
            ultimo_error_pull: Exception | None = None

            with self.db.write_transaction() as conn:
                for remota, local, pk_fld in tablas_pull:
                    endpoint_pull = f"{url_base}/rest/v1/{remota}?select=*"
                    try:
                        status, body, _ = ejecutar_request_http(
                            config=cfg,
                            url=endpoint_pull,
                            method="GET",
                            headers=headers_base,
                            timeout_sec=15,
                        )
                        if 200 <= status < 300:
                            remotos = json.loads(body.decode("utf-8")) if body else []
                            if not remotos:
                                continue
                            cols_locales = [
                                row["name"]
                                for row in conn.execute(f"PRAGMA table_info({local});").fetchall()
                            ]
                            cols_set = set(cols_locales)
                            pk_cols = [c.strip() for c in pk_fld.split(",")]
                            ahora_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

                            for r in remotos:
                                recibidos += 1
                                # Anti-colisión en novedades por ID
                                if local == "novedades":
                                    row_loc = conn.execute(
                                        "SELECT legajo, fecha_inicio, sync_status, updated_at FROM novedades WHERE id = ?;",
                                        (r["id"],),
                                    ).fetchone()
                                    if row_loc and row_loc["sync_status"] == "pending":
                                        f_loc_iso = normalizar_valor_fecha(row_loc["fecha_inicio"])
                                        f_rem_iso = normalizar_valor_fecha(r["fecha_inicio"])
                                        if str(row_loc["legajo"]) != str(r["legajo"]) or f_loc_iso != f_rem_iso:
                                            max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM novedades;").fetchone()[0]
                                            nuevo_id = max_id + 1
                                            conn.execute("UPDATE novedades SET id = ? WHERE id = ?;", (nuevo_id, r["id"]))
                                            conn.execute("UPDATE novedad_reemplazos SET novedad_id = ? WHERE novedad_id = ?;", (nuevo_id, r["id"]))
                                            conn.execute("UPDATE sync_outbox SET registro_pk = ? WHERE tabla = 'novedades' AND registro_pk = ?;", (str(nuevo_id), str(r["id"])))
                                        else:
                                            continue

                                    def _a_ddmmyyyy(val: Any) -> str | None:
                                        iso = normalizar_valor_fecha(val)
                                        if not iso:
                                            return None
                                        p = iso.split("-")
                                        return f"{p[2]}/{p[1]}/{p[0]}" if len(p) == 3 else str(val)

                                    upd_val = r.get("updated_at") or ahora_iso
                                    conn.execute(
                                        """INSERT OR REPLACE INTO novedades
                                           (id, registrado_en, legajo, apellidos_nombres, especialidad, dotacion,
                                            turnos, franco, novedad, fecha_inicio, fecha_fin, referencia_estacion,
                                            supervisor, observaciones, usuario_windows, usuario_id, activo, sync_status, updated_at)
                                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'synced', ?);""",
                                        (
                                            r["id"], r["registrado_en"], r["legajo"], r.get("apellidos_nombres", ""),
                                            r.get("especialidad", ""), r.get("dotacion", ""), r.get("turnos", ""),
                                            r.get("franco", ""), r["novedad"],
                                            _a_ddmmyyyy(r["fecha_inicio"]) or r["fecha_inicio"],
                                            _a_ddmmyyyy(r.get("fecha_fin")),
                                            r.get("referencia_estacion", ""), r.get("supervisor", ""), r.get("observaciones"),
                                            r.get("usuario_windows"), r.get("usuario_id"), 1 if r.get("activo", True) else 0,
                                            upd_val,
                                        ),
                                    )
                                    if propagar_a_canal_opuesto:
                                        cambio_real = row_loc is None or str(row_loc["updated_at"] or "") != str(upd_val)
                                        if cambio_real:
                                            OutboxQueue.encolar_puente(conn, "novedades", str(r["id"]), r, canal_origen="supabase")
                                    continue

                                # Upsert genérico para las demás 9 tablas sincronizables
                                if not all(r.get(c) is not None for c in pk_cols):
                                    continue
                                where_pk = " AND ".join(f"{c} = ?" for c in pk_cols)
                                vals_pk = tuple(r[c] for c in pk_cols)
                                existente = conn.execute(
                                    f"SELECT * FROM {local} WHERE {where_pk} LIMIT 1;",
                                    vals_pk,
                                ).fetchone()
                                if existente and "sync_status" in cols_set and existente["sync_status"] == "pending":
                                    # Respetar cambios locales pendientes de subir
                                    continue

                                fila_limpia: dict[str, Any] = {}
                                for col in cols_locales:
                                    if col == "sync_status":
                                        fila_limpia[col] = "synced"
                                    elif col == "updated_at":
                                        fila_limpia[col] = r.get("updated_at") or ahora_iso
                                    elif col == "actualizado_en":
                                        fila_limpia[col] = r.get("actualizado_en") or r.get("updated_at") or ahora_iso
                                    elif col in r:
                                        val = r[col]
                                        if isinstance(val, bool):
                                            val = 1 if val else 0
                                        fila_limpia[col] = val

                                if not fila_limpia:
                                    continue
                                cols_ins = list(fila_limpia.keys())
                                ph = ", ".join("?" for _ in cols_ins)
                                conn.execute(
                                    f"INSERT OR REPLACE INTO {local} ({', '.join(cols_ins)}) VALUES ({ph});",
                                    tuple(fila_limpia[c] for c in cols_ins),
                                )
                                if propagar_a_canal_opuesto:
                                    cambio_real = existente is None or (
                                        "updated_at" in cols_set
                                        and str(dict(existente).get("updated_at") or "") != str(fila_limpia.get("updated_at") or "")
                                    )
                                    if cambio_real:
                                        pk_str = "_".join(str(v) for v in vals_pk)
                                        OutboxQueue.encolar_puente(conn, local, pk_str, fila_limpia, canal_origen="supabase")
                        else:
                            errores_pull += 1
                            ultimo_error_pull = ConnectionError(f"HTTP {status} consultando {remota}")
                    except (ConnectionError, TimeoutError, OSError) as pull_net_ex:
                        errores_pull += 1
                        ultimo_error_pull = pull_net_ex
                        logger.debug("Error de red en pull de %s: %s", remota, pull_net_ex)
                        if recibidos == 0:
                            raise pull_net_ex
                    except Exception as pull_ex:
                        errores_pull += 1
                        ultimo_error_pull = pull_ex
                        logger.debug("Error en pull de %s: %s", remota, pull_ex)

            if errores_pull >= len(tablas_pull) and ultimo_error_pull is not None:
                raise ultimo_error_pull

        return enviados, recibidos


SupabaseSyncClient = SupabaseSyncEngine

