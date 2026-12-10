"""Diálogo de configuración de sincronización multimodo (Solo Local / Carpeta Compartida SMB / Supabase)."""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from src.core.config import cargar_configuracion_app, guardar_configuracion_app
from src.services.shared_sqlite_sync import SharedSQLiteSyncEngine
from src.services.sync_service import (
    MODO_ANILLO,
    MODO_LOCAL,
    MODO_SHARED_SQLITE,
    MODO_SUPABASE,
    SyncService,
)
from src.ui.views.dialogs.base_dialog import BaseDialog


class SincronizacionConfigDialog(BaseDialog):
    """Ventana de configuración de sincronización Local-First, SMB/CIFS, Supabase y Modo Anillo."""

    configuracion_guardada = Signal(dict)

    def __init__(
        self,
        sync_service: Optional[SyncService] = None,
        on_trigger_sync: Optional[Callable[[bool], None]] = None,
        on_abrir_supabase_avanzado: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent, maximizable=True)
        self.sync_service = sync_service
        self._on_trigger_sync = on_trigger_sync
        self._on_abrir_supabase_avanzado = on_abrir_supabase_avanzado

        self.setWindowTitle("Configuración y Cola de Sincronización — RENO")
        self.resize(980, 680)
        self.setMinimumSize(760, 540)

        self._init_ui()
        self._cargar_config()
        self._recargar_cola_pendientes()

    def _init_ui(self) -> None:
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(14, 14, 14, 14)
        root_layout.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        root_layout.addWidget(self.tabs, 1)

        # =====================================================================
        # PESTAÑA 1: CONFIGURACIÓN DE SINCRONIZACIÓN
        # =====================================================================
        tab_cfg = QWidget()
        layout = QVBoxLayout(tab_cfg)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(10)

        lbl_titulo = QLabel("🔄 Modo de Sincronización de Base de Datos (Local-First)")
        lbl_titulo.setStyleSheet("font-size: 13pt; font-weight: bold; color: #1E3A8A;")
        layout.addWidget(lbl_titulo)

        lbl_sub = QLabel(
            "La aplicación siempre opera de forma inmediata sobre su SQLite local (WAL). "
            "La sincronización se ejecuta en segundo plano sin bloquear la interfaz."
        )
        lbl_sub.setWordWrap(True)
        lbl_sub.setStyleSheet("color: #475569; font-size: 9.5pt;")
        layout.addWidget(lbl_sub)

        # 1. Selector visual de modo
        grp_modo = QGroupBox("1. Seleccionar Destino de Sincronización")
        lay_modo = QVBoxLayout(grp_modo)
        lay_modo.setSpacing(8)

        self.bg_modo = QButtonGroup(self)
        self.rb_local = QRadioButton("🏠 Solo Local (Sin sincronización externa)")
        self.rb_shared = QRadioButton("📁 Carpeta Compartida en Red (SMB/CIFS / Ruta UNC / Unidad Mapeada)")
        self.rb_supabase = QRadioButton("☁️ Nube (Supabase PostgreSQL)")
        self.rb_ring = QRadioButton("🔁 Modo Anillo / Failover Automático (Red Compartida ↔ Supabase)")

        for rb in (self.rb_local, self.rb_shared, self.rb_supabase, self.rb_ring):
            rb.setStyleSheet("font-weight: 600;")
            self.bg_modo.addButton(rb)
            lay_modo.addWidget(rb)
            rb.toggled.connect(self._actualizar_visibilidad_paneles)

        # Sub-panel de prioridad del anillo
        self.widget_ring_opts = QWidget()
        lay_ring = QVBoxLayout(self.widget_ring_opts)
        lay_ring.setContentsMargins(20, 4, 0, 4)
        lay_ring.setSpacing(6)
        lbl_ring_info = QLabel(
            "Sincroniza contra ambos canales y hace failover automático si uno cae o está bloqueado. "
            "Si este puesto solo dispone de uno de los dos canales, dejá el otro vacío y operará igual."
        )
        lbl_ring_info.setWordWrap(True)
        lbl_ring_info.setStyleSheet("color: #0369A1; font-size: 9pt;")
        lay_ring.addWidget(lbl_ring_info)

        fila_prio = QHBoxLayout()
        fila_prio.addWidget(QLabel("Canal primario:"))
        self.combo_ring_primary = QComboBox()
        self.combo_ring_primary.addItem("📁 Red Compartida primero (LAN → Nube)", MODO_SHARED_SQLITE)
        self.combo_ring_primary.addItem("☁️ Supabase primero (Nube → LAN)", MODO_SUPABASE)
        fila_prio.addWidget(self.combo_ring_primary)
        fila_prio.addStretch(1)
        lay_ring.addLayout(fila_prio)
        lay_modo.addWidget(self.widget_ring_opts)

        layout.addWidget(grp_modo)

        # 2. Panel Carpeta Compartida SMB/CIFS
        self.grp_shared = QGroupBox("2. Base de Datos Compartida en Red (Segura: DELETE + FULL)")
        lay_shared = QVBoxLayout(self.grp_shared)
        lay_shared.setSpacing(10)

        lbl_info_smb = QLabel(
            "Las conexiones a la base compartida fuerzan <b>journal_mode = DELETE</b>, "
            "<b>synchronous = FULL</b> y transacciones atómicas efímeras para prevenir corrupción en SMB/CIFS."
        )
        lbl_info_smb.setWordWrap(True)
        lbl_info_smb.setStyleSheet("color: #1E40AF; font-size: 9pt;")
        lay_shared.addWidget(lbl_info_smb)

        fila_ruta = QHBoxLayout()
        self.txt_shared_path = QLineEdit()
        self.txt_shared_path.setPlaceholderText(r"Ej: \\servidor\compartido\reno_shared.sqlite o Z:\RENO\reno_shared.sqlite")
        self.btn_examinar_shared = QPushButton("📂 Examinar...")
        self.btn_examinar_shared.setObjectName("btnSecondary")
        self.btn_examinar_shared.setMinimumHeight(34)
        self.btn_examinar_shared.clicked.connect(self._examinar_ruta_compartida)
        fila_ruta.addWidget(self.txt_shared_path, 1)
        fila_ruta.addWidget(self.btn_examinar_shared)
        lay_shared.addLayout(fila_ruta)

        fila_test = QHBoxLayout()
        self.btn_probar_red = QPushButton("🔌 Probar Conexión y Permisos de Red")
        self.btn_probar_red.setObjectName("btnSecondary")
        self.btn_probar_red.setMinimumHeight(36)
        self.btn_probar_red.clicked.connect(self._probar_conexion_red)
        fila_test.addWidget(self.btn_probar_red)
        fila_test.addStretch(1)
        lay_shared.addLayout(fila_test)

        self.lbl_diagnostico = QLabel("")
        self.lbl_diagnostico.setWordWrap(True)
        self.lbl_diagnostico.setVisible(False)
        lay_shared.addWidget(self.lbl_diagnostico)

        layout.addWidget(self.grp_shared)

        # 3. Panel Supabase
        self.grp_supabase = QGroupBox("2. Configuración Rápida de Supabase")
        lay_supa = QVBoxLayout(self.grp_supabase)
        form_supa = QFormLayout()
        self.txt_supa_url = QLineEdit()
        self.txt_supa_url.setPlaceholderText("https://xxxx.supabase.co")
        self.txt_supa_key = QLineEdit()
        self.txt_supa_key.setEchoMode(QLineEdit.Password)
        self.txt_supa_key.setPlaceholderText("sb_publishable_...")
        form_supa.addRow("Supabase URL:", self.txt_supa_url)
        form_supa.addRow("Supabase Key:", self.txt_supa_key)
        lay_supa.addLayout(form_supa)

        if self._on_abrir_supabase_avanzado is not None:
            btn_avanzado = QPushButton("⚙️ Abrir Parámetros Avanzados y Proxy Supabase...")
            btn_avanzado.setObjectName("btnSecondary")
            btn_avanzado.setMinimumHeight(34)
            btn_avanzado.clicked.connect(self._abrir_supabase_avanzado)
            lay_supa.addWidget(btn_avanzado)

        layout.addWidget(self.grp_supabase)

        # 4. Programación y acciones
        grp_prog = QGroupBox("3. Sincronización Automática en Segundo Plano")
        lay_prog = QFormLayout(grp_prog)
        self.chk_auto_sync = QCheckBox("Activar sincronización periódica automática en segundo plano")
        lay_prog.addRow(self.chk_auto_sync)

        self.spin_intervalo_seg = QSpinBox()
        self.spin_intervalo_seg.setRange(15, 600)
        self.spin_intervalo_seg.setValue(45)
        self.spin_intervalo_seg.setSuffix(" seg")
        self.spin_intervalo_seg.setFixedWidth(120)
        lay_prog.addRow("Intervalo de sincronización:", self.spin_intervalo_seg)
        layout.addWidget(grp_prog)

        layout.addStretch(1)
        self.tabs.addTab(tab_cfg, "⚙️ Configuración")

        # =====================================================================
        # PESTAÑA 2: COLA DE PENDIENTES (sync_outbox)
        # =====================================================================
        tab_cola = QWidget()
        lay_cola = QVBoxLayout(tab_cola)
        lay_cola.setContentsMargins(10, 10, 10, 10)
        lay_cola.setSpacing(8)

        self.lbl_resumen_cola = QLabel("Sin datos de cola cargados.")
        self.lbl_resumen_cola.setWordWrap(True)
        self.lbl_resumen_cola.setStyleSheet("font-weight: 600; color: #1E3A8A;")
        lay_cola.addWidget(self.lbl_resumen_cola)

        # Tabla 1: Resumen agrupado por tabla y operación
        lbl_t1 = QLabel("Resumen por tabla y operación (clic en una fila para filtrar el detalle):")
        lbl_t1.setStyleSheet("font-weight: 600; font-size: 9pt;")
        lay_cola.addWidget(lbl_t1)

        self.tbl_resumen_outbox = QTableWidget(0, 7)
        self.tbl_resumen_outbox.setHorizontalHeaderLabels([
            "Tabla",
            "Operación",
            "Total Pend.",
            "Pend. Red (SMB)",
            "Pend. Nube",
            "Con Error",
            "Último Error",
        ])
        self.tbl_resumen_outbox.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_resumen_outbox.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_resumen_outbox.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tbl_resumen_outbox.setAlternatingRowColors(True)
        self.tbl_resumen_outbox.verticalHeader().setVisible(False)
        self.tbl_resumen_outbox.setMaximumHeight(185)
        hdr_res = self.tbl_resumen_outbox.horizontalHeader()
        hdr_res.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hdr_res.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        hdr_res.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hdr_res.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        hdr_res.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        hdr_res.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        hdr_res.setSectionResizeMode(6, QHeaderView.Stretch)
        self.tbl_resumen_outbox.cellClicked.connect(self._on_resumen_cell_clicked)
        lay_cola.addWidget(self.tbl_resumen_outbox)

        # Barra de filtros y mantenimiento de cola
        barra_filtros = QHBoxLayout()
        barra_filtros.setSpacing(8)
        barra_filtros.addWidget(QLabel("Tabla:"))
        self.combo_filtro_tabla = QComboBox()
        self.combo_filtro_tabla.setMinimumWidth(160)
        self.combo_filtro_tabla.addItem("Todas")
        self.combo_filtro_tabla.currentTextChanged.connect(self._recargar_detalle_outbox)
        barra_filtros.addWidget(self.combo_filtro_tabla)

        barra_filtros.addWidget(QLabel("Canal / Estado:"))
        self.combo_filtro_estado = QComboBox()
        self.combo_filtro_estado.addItem("Todos los pendientes", "todos")
        self.combo_filtro_estado.addItem("Pendientes Red (SMB)", "smb")
        self.combo_filtro_estado.addItem("Pendientes Nube (Supabase)", "supabase")
        self.combo_filtro_estado.addItem("Solo con Error", "error")
        self.combo_filtro_estado.currentIndexChanged.connect(self._recargar_detalle_outbox)
        barra_filtros.addWidget(self.combo_filtro_estado)

        self.btn_refrescar_cola = QPushButton("🔄 Actualizar")
        self.btn_refrescar_cola.setObjectName("btnSecondary")
        self.btn_refrescar_cola.clicked.connect(self._recargar_cola_pendientes)
        barra_filtros.addWidget(self.btn_refrescar_cola)

        self.btn_reintentar_err = QPushButton("🔁 Reintentar Errores")
        self.btn_reintentar_err.setObjectName("btnSecondary")
        self.btn_reintentar_err.clicked.connect(self._reintentar_errores_outbox)
        barra_filtros.addWidget(self.btn_reintentar_err)

        self.btn_purgar_entregados = QPushButton("🧹 Purgar Entregados")
        self.btn_purgar_entregados.setObjectName("btnSecondary")
        self.btn_purgar_entregados.clicked.connect(self._purgar_entregados_outbox)
        barra_filtros.addWidget(self.btn_purgar_entregados)

        self.btn_descartar_filtrados = QPushButton("🗑️ Descartar Filtrados")
        self.btn_descartar_filtrados.setObjectName("btnSecondary")
        self.btn_descartar_filtrados.clicked.connect(self._descartar_filtrados_outbox)
        barra_filtros.addWidget(self.btn_descartar_filtrados)

        barra_filtros.addStretch(1)
        lay_cola.addLayout(barra_filtros)

        # Tabla 2: Detalle de registros pendientes (hasta 500 más recientes según filtro)
        self.tbl_detalle_outbox = QTableWidget(0, 10)
        self.tbl_detalle_outbox.setHorizontalHeaderLabels([
            "ID",
            "Tabla",
            "Clave (PK)",
            "Operación",
            "Estado",
            "Red (SMB)",
            "Nube",
            "Intentos",
            "Creado en",
            "Último Error",
        ])
        self.tbl_detalle_outbox.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl_detalle_outbox.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.tbl_detalle_outbox.setAlternatingRowColors(True)
        self.tbl_detalle_outbox.verticalHeader().setVisible(False)
        hdr_det = self.tbl_detalle_outbox.horizontalHeader()
        for idx_c in range(9):
            hdr_det.setSectionResizeMode(idx_c, QHeaderView.ResizeToContents)
        hdr_det.setSectionResizeMode(9, QHeaderView.Stretch)
        lay_cola.addWidget(self.tbl_detalle_outbox, 1)

        self.tabs.addTab(tab_cola, "📋 Cola Pendiente")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # Botonera inferior global
        botones = QHBoxLayout()
        self.btn_sync_todo = QPushButton("🔄 Sincronizar Todo Ahora")
        self.btn_sync_todo.setObjectName("btnSecondary")
        self.btn_sync_todo.setMinimumHeight(38)
        self.btn_sync_todo.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.btn_sync_todo.clicked.connect(self._sincronizar_todo_ahora)
        botones.addWidget(self.btn_sync_todo)

        botones.addStretch(1)

        self.btn_cancelar = QPushButton("Cancelar")
        self.btn_cancelar.setObjectName("btnSecondary")
        self.btn_cancelar.setMinimumHeight(38)
        self.btn_cancelar.clicked.connect(self.reject)
        botones.addWidget(self.btn_cancelar)

        self.btn_guardar = QPushButton("💾 Guardar Configuración")
        self.btn_guardar.setMinimumHeight(38)
        self.btn_guardar.clicked.connect(self._guardar_y_cerrar)
        botones.addWidget(self.btn_guardar)

        root_layout.addLayout(botones)

    def _cargar_config(self) -> None:
        cfg = cargar_configuracion_app()
        modo = str(cfg.get("sync_mode") or "").strip().upper()
        if modo not in (MODO_LOCAL, MODO_SHARED_SQLITE, MODO_SUPABASE, MODO_ANILLO):
            if self.sync_service is not None:
                modo = self.sync_service.get_mode()
            else:
                modo = MODO_SUPABASE if (cfg.get("supabase_url") and cfg.get("supabase_anon_key")) else MODO_LOCAL

        if modo == MODO_SHARED_SQLITE:
            self.rb_shared.setChecked(True)
        elif modo == MODO_SUPABASE:
            self.rb_supabase.setChecked(True)
        elif modo == MODO_ANILLO:
            self.rb_ring.setChecked(True)
        else:
            self.rb_local.setChecked(True)

        primario = str(cfg.get("sync_ring_primary") or MODO_SHARED_SQLITE).strip().upper()
        idx_prio = self.combo_ring_primary.findData(primario)
        if idx_prio >= 0:
            self.combo_ring_primary.setCurrentIndex(idx_prio)

        self.txt_shared_path.setText(str(cfg.get("shared_sqlite_path") or ""))
        self.txt_supa_url.setText(str(cfg.get("supabase_url") or ""))
        self.txt_supa_key.setText(str(cfg.get("supabase_anon_key") or ""))
        self.chk_auto_sync.setChecked(bool(cfg.get("sync_auto_enabled", True)))
        self.spin_intervalo_seg.setValue(int(cfg.get("sync_interval_sec") or 45))
        self._actualizar_visibilidad_paneles()

    def _modo_seleccionado(self) -> str:
        if self.rb_shared.isChecked():
            return MODO_SHARED_SQLITE
        if self.rb_supabase.isChecked():
            return MODO_SUPABASE
        if self.rb_ring.isChecked():
            return MODO_ANILLO
        return MODO_LOCAL

    def _actualizar_visibilidad_paneles(self) -> None:
        modo = self._modo_seleccionado()
        self.widget_ring_opts.setVisible(modo == MODO_ANILLO)
        self.grp_shared.setVisible(modo in (MODO_SHARED_SQLITE, MODO_ANILLO))
        self.grp_supabase.setVisible(modo in (MODO_SUPABASE, MODO_ANILLO))
        self.btn_sync_todo.setEnabled(modo != MODO_LOCAL)

    def _examinar_ruta_compartida(self) -> None:
        ruta_actual = self.txt_shared_path.text().strip() or "reno_shared.sqlite"
        ruta, _ = QFileDialog.getSaveFileName(
            self,
            "Seleccionar o crear base SQLite compartida en red",
            ruta_actual,
            "SQLite (*.sqlite *.sqlite3 *.db);;Todos (*.*)",
            options=QFileDialog.DontConfirmOverwrite,
        )
        if ruta:
            self.txt_shared_path.setText(ruta)

    def _probar_conexion_red(self) -> None:
        ruta = self.txt_shared_path.text().strip()
        ok, msg = SharedSQLiteSyncEngine.test_connection(ruta)
        self.lbl_diagnostico.setVisible(True)
        if ok:
            self.lbl_diagnostico.setText(f"✅ {msg}")
            self.lbl_diagnostico.setStyleSheet(
                "padding: 8px; border-radius: 4px; background-color: #DCFCE7; color: #166534; font-weight: 600;"
            )
        else:
            self.lbl_diagnostico.setText(f"❌ {msg}")
            self.lbl_diagnostico.setStyleSheet(
                "padding: 8px; border-radius: 4px; background-color: #FEE2E2; color: #991B1B; font-weight: 600;"
            )

    def _abrir_supabase_avanzado(self) -> None:
        if self._on_abrir_supabase_avanzado:
            self._on_abrir_supabase_avanzado()

    def _construir_config_actualizada(self) -> dict[str, Any]:
        cfg = cargar_configuracion_app()
        modo = self._modo_seleccionado()
        raw_shared = self.txt_shared_path.text().strip()
        if raw_shared:
            try:
                norm_shared = str(SharedSQLiteSyncEngine.normalizar_ruta_compartida(raw_shared))
                if norm_shared != raw_shared:
                    raw_shared = norm_shared
                    self.txt_shared_path.setText(raw_shared)
            except Exception:
                pass
        cfg["sync_mode"] = modo
        cfg["sync_ring_primary"] = str(self.combo_ring_primary.currentData() or MODO_SHARED_SQLITE)
        cfg["shared_sqlite_path"] = raw_shared
        cfg["supabase_url"] = self.txt_supa_url.text().strip().rstrip("/")
        cfg["supabase_anon_key"] = self.txt_supa_key.text().strip()
        cfg["sync_auto_enabled"] = self.chk_auto_sync.isChecked()
        cfg["sync_interval_sec"] = int(self.spin_intervalo_seg.value())
        cfg["autosync_habilitado"] = bool(modo in (MODO_SUPABASE, MODO_ANILLO) and cfg["sync_auto_enabled"])
        return cfg

    def _validar_antes_de_guardar(self) -> bool:
        modo = self._modo_seleccionado()
        tiene_smb = bool(self.txt_shared_path.text().strip())
        tiene_sb = bool(self.txt_supa_url.text().strip() and self.txt_supa_key.text().strip())
        if modo == MODO_SHARED_SQLITE and not tiene_smb:
            QMessageBox.warning(
                self,
                "Ruta Requerida",
                "Ingrese la ruta local o UNC de la base SQLite compartida antes de guardar.",
            )
            return False
        if modo == MODO_SUPABASE and not tiene_sb:
            QMessageBox.warning(
                self,
                "Credenciales Requeridas",
                "Ingrese tanto la URL como la Key de Supabase antes de guardar.",
            )
            return False
        if modo == MODO_ANILLO and not (tiene_smb or tiene_sb):
            QMessageBox.warning(
                self,
                "Destino Requerido",
                "En Modo Anillo debe configurar al menos un destino (Carpeta Compartida SMB o Supabase).",
            )
            return False
        return True

    def _sincronizar_todo_ahora(self) -> None:
        if not self._validar_antes_de_guardar():
            return
        cfg = self._construir_config_actualizada()
        if not guardar_configuracion_app(cfg):
            QMessageBox.warning(
                self,
                "Error al Guardar",
                "No se pudo guardar reno_config.json. Verificá permisos de escritura en la carpeta de la aplicación.",
            )
            return
        if self.sync_service is not None:
            self.sync_service.resetear_circuit_breaker()
        self.configuracion_guardada.emit(cfg)

        if self._on_trigger_sync is not None:
            self._on_trigger_sync(True)
            QMessageBox.information(
                self,
                "Sincronización Iniciada",
                "Se inició la sincronización completa en segundo plano.\n"
                "Podés seguir operando normalmente; el estado se actualizará en la barra inferior.",
            )
        elif self.sync_service is not None:
            res = self.sync_service.sincronizar_pendientes(forzar_todo=True, ignorar_cooldown=True)
            if res.get("ok"):
                QMessageBox.information(
                    self,
                    "Sincronización Completada",
                    f"Enviados: {res.get('enviados', 0)} | Recibidos: {res.get('recibidos', 0)}",
                )
            else:
                QMessageBox.warning(
                    self,
                    "Sincronización en Modo Offline",
                    res.get("error") or res.get("mensaje") or "No se pudo conectar al destino.",
                )

    def _guardar_y_cerrar(self) -> None:
        if not self._validar_antes_de_guardar():
            return
        cfg = self._construir_config_actualizada()
        if not guardar_configuracion_app(cfg):
            QMessageBox.warning(
                self,
                "Error al Guardar",
                "No se pudo guardar reno_config.json. Verificá permisos de escritura en la carpeta de la aplicación.",
            )
            return
        if self.sync_service is not None:
            self.sync_service.resetear_circuit_breaker()
        self.configuracion_guardada.emit(cfg)
        self.accept()

    # =========================================================================
    # INSPECTOR DE COLA PENDIENTE (sync_outbox)
    # =========================================================================
    def _on_tab_changed(self, idx: int) -> None:
        if idx == 1:
            self._recargar_cola_pendientes()

    def _on_resumen_cell_clicked(self, row: int, _col: int) -> None:
        item = self.tbl_resumen_outbox.item(row, 0)
        if item is None:
            return
        tabla = item.text().strip()
        idx_t = self.combo_filtro_tabla.findText(tabla)
        if idx_t >= 0:
            self.combo_filtro_tabla.setCurrentIndex(idx_t)

    def _obtener_filtros_cola(self) -> tuple[str | None, str | None, bool]:
        tabla_sel = self.combo_filtro_tabla.currentText().strip()
        tabla = None if (not tabla_sel or tabla_sel == "Todas") else tabla_sel
        est = str(self.combo_filtro_estado.currentData() or "todos")
        filtro_canal = est if est in ("smb", "supabase") else None
        solo_errores = est == "error"
        return tabla, filtro_canal, solo_errores

    def _recargar_cola_pendientes(self) -> None:
        if self.sync_service is None or not hasattr(self.sync_service, "outbox"):
            self.lbl_resumen_cola.setText("Cola no disponible en este contexto.")
            self.tabs.setTabText(1, "📋 Cola Pendiente")
            return

        outbox = self.sync_service.outbox
        try:
            resumen = outbox.resumen_pendientes()
            total = outbox.contar_pendientes()
            pend_smb = outbox.contar_pendientes("smb")
            pend_sb = outbox.contar_pendientes("supabase")
        except Exception as ex:
            self.lbl_resumen_cola.setText(f"Error consultando cola sync_outbox: {ex}")
            return

        self.tabs.setTabText(1, f"📋 Cola Pendiente ({total})")
        self.lbl_resumen_cola.setText(
            f"Total en cola: {total:,} registros  |  Pendientes Red (SMB): {pend_smb:,}  |  Pendientes Nube (Supabase): {pend_sb:,}"
        )

        # Poblar tabla resumen
        self.tbl_resumen_outbox.setRowCount(len(resumen))
        tablas_vistas: list[str] = []
        for r_idx, row in enumerate(resumen):
            tab = str(row.get("tabla") or "")
            if tab and tab not in tablas_vistas:
                tablas_vistas.append(tab)
            vals = [
                tab,
                str(row.get("operacion") or ""),
                str(int(row.get("total") or 0)),
                str(int(row.get("pendientes_smb") or 0)),
                str(int(row.get("pendientes_supabase") or 0)),
                str(int(row.get("con_error") or 0)),
                str(row.get("ultimo_error") or ""),
            ]
            for c_idx, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c_idx in (2, 3, 4, 5):
                    it.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.tbl_resumen_outbox.setItem(r_idx, c_idx, it)

        # Actualizar combo de tablas preservando selección previa
        sel_prev = self.combo_filtro_tabla.currentText()
        self.combo_filtro_tabla.blockSignals(True)
        self.combo_filtro_tabla.clear()
        self.combo_filtro_tabla.addItem("Todas")
        for t in sorted(tablas_vistas):
            self.combo_filtro_tabla.addItem(t)
        idx_prev = self.combo_filtro_tabla.findText(sel_prev)
        self.combo_filtro_tabla.setCurrentIndex(idx_prev if idx_prev >= 0 else 0)
        self.combo_filtro_tabla.blockSignals(False)

        self._recargar_detalle_outbox()

    def _recargar_detalle_outbox(self) -> None:
        if self.sync_service is None or not hasattr(self.sync_service, "outbox"):
            return
        tabla, filtro_canal, solo_errores = self._obtener_filtros_cola()
        try:
            filas = self.sync_service.outbox.listar_detalle_pendientes(
                tabla=tabla,
                filtro_canal=filtro_canal,
                solo_errores=solo_errores,
                limite=500,
            )
        except Exception:
            filas = []

        self.tbl_detalle_outbox.setRowCount(len(filas))
        for r_idx, row in enumerate(filas):
            vals = [
                str(row.get("id") or ""),
                str(row.get("tabla") or ""),
                str(row.get("registro_pk") or ""),
                str(row.get("operacion") or ""),
                str(row.get("estado") or ""),
                "✅" if int(row.get("synced_smb") or 0) else "⏳",
                "✅" if int(row.get("synced_supabase") or 0) else "⏳",
                str(int(row.get("intentos") or 0)),
                str(row.get("creado_en") or ""),
                str(row.get("ultimo_error") or ""),
            ]
            for c_idx, val in enumerate(vals):
                it = QTableWidgetItem(val)
                if c_idx in (0, 5, 6, 7):
                    it.setTextAlignment(Qt.AlignCenter)
                self.tbl_detalle_outbox.setItem(r_idx, c_idx, it)

    def _reintentar_errores_outbox(self) -> None:
        if self.sync_service is None:
            return
        tabla, _, _ = self._obtener_filtros_cola()
        actualizados = self.sync_service.outbox.reintentar_errores(tabla=tabla)
        self.sync_service.resetear_circuit_breaker()
        self._recargar_cola_pendientes()
        QMessageBox.information(
            self,
            "Reintento de Errores",
            f"Se restablecieron {actualizados} registro(s) con error a estado PENDIENTE.",
        )

    def _purgar_entregados_outbox(self) -> None:
        if self.sync_service is None:
            return
        cfg = cargar_configuracion_app()
        modo = self.sync_service.get_mode()
        has_smb = bool(str(cfg.get("shared_sqlite_path") or "").strip())
        has_sb = bool(
            str(cfg.get("supabase_url") or "").strip()
            and str(cfg.get("supabase_anon_key") or cfg.get("supabase_key") or "").strip()
        )
        if modo == MODO_SHARED_SQLITE:
            purgados = self.sync_service.outbox.purgar_entregados(requiere_smb=True, requiere_supabase=False)
        elif modo == MODO_SUPABASE:
            purgados = self.sync_service.outbox.purgar_entregados(requiere_smb=False, requiere_supabase=True)
        else:
            purgados = self.sync_service.outbox.purgar_entregados(requiere_smb=has_smb, requiere_supabase=has_sb)
        self._recargar_cola_pendientes()
        QMessageBox.information(
            self,
            "Cola Purgada",
            f"Se eliminaron {purgados} registro(s) que ya estaban entregados a los canales activos.",
        )

    def _descartar_filtrados_outbox(self) -> None:
        if self.sync_service is None:
            return
        tabla, filtro_canal, solo_errores = self._obtener_filtros_cola()
        desc_filtro = f"tabla '{tabla}'" if tabla else "TODAS las tablas"
        if solo_errores:
            desc_filtro += " (solo con error)"
        elif filtro_canal:
            desc_filtro += f" (pendientes de {filtro_canal.upper()})"

        resp = QMessageBox.question(
            self,
            "Confirmar Descarte de Pendientes",
            f"¿Seguro que deseás eliminar de la cola de sincronización los registros de {desc_filtro}?\n\n"
            "Esto NO borra los datos locales, solo quita las tareas pendientes de envío en sync_outbox.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if resp != QMessageBox.Yes:
            return

        eliminados = self.sync_service.outbox.descartar_pendientes(
            tabla=tabla,
            filtro_canal=filtro_canal,
            solo_errores=solo_errores,
        )
        self._recargar_cola_pendientes()
        QMessageBox.information(
            self,
            "Pendientes Descartados",
            f"Se descartaron {eliminados} registro(s) de la cola de sincronización.",
        )
