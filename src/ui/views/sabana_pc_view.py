"""Vista unificada de Sábana (PC): Descendente (Llegadas a PC) y Ascendente (Salidas de PC) lado a lado.

Replica la sábana operativa de Excel con los datos vivos de SQLite:
- Panel izquierdo: ⬇️ Sábana Descendente (Llegadas a PC) con bloque PERSONAL (celeste).
- Panel derecho: ⬆️ Sábana Ascendente (Salidas de PC) con PARA TREN/HORA EN y bloque PERSONAL (durazno).
- Modo En Vivo (-1h / +4h desde la hora actual, auto-actualizable cada 60s).
- Modo Día Completo con carga progresiva por scroll (bloques de 60 filas) en cada grilla.
- Scroll horizontal independiente y exportación directa a Excel (.xlsx) con ambas hojas.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import QDate, QModelIndex, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from src.core.logger import get_logger
from src.core.theme import obtener_tema_visual
from src.services.excel_service import ExcelService
from src.services.records_service import RecordsService
from src.ui.models.base_table_model import BaseTableModel

logger = get_logger("SabanaPCView")

BLOQUE_SCROLL_FILAS = 60


class TrenSeparatorDelegate(QStyledItemDelegate):
    """Dibuja una línea inferior destacada al cambiar de N° de Tren."""

    def __init__(self, get_tema_oscuro_fn: Callable[[], bool], parent=None):
        super().__init__(parent)
        self.get_tema_oscuro_fn = get_tema_oscuro_fn

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        super().paint(painter, option, index)
        model = index.model()
        if not model or not hasattr(model, "get_row"):
            return

        curr_row = index.row()
        total_rows = model.rowCount()
        if curr_row < total_rows - 1:
            row_curr = model.get_row(curr_row) or {}
            row_next = model.get_row(curr_row + 1) or {}
            if row_curr.get("nro_tren") != row_next.get("nro_tren"):
                painter.save()
                es_oscuro = self.get_tema_oscuro_fn()
                color_borde = QColor("#38BDF8") if es_oscuro else QColor("#1E3A8A")
                painter.setPen(QPen(color_borde, 2))
                r = option.rect
                painter.drawLine(r.left(), r.bottom(), r.right(), r.bottom())
                painter.restore()


class SabanaPCView(QWidget):
    """Vista unificada con Sábana Descendente (izq.) y Sábana Ascendente (der.) en un splitter horizontal."""

    tren_seleccionado = Signal(str)

    def __init__(
        self,
        records_service: RecordsService,
        excel_service: ExcelService,
        checkable_combo_cls=None,
        parent=None,
    ):
        super().__init__(parent)
        self.records_service = records_service
        self.excel_service = excel_service
        self._checkable_combo_cls = checkable_combo_cls

        self._filas_desc_all: List[Dict[str, Any]] = []
        self._filas_asc_all: List[Dict[str, Any]] = []
        self._mostradas_desc: int = 0
        self._mostradas_asc: int = 0
        self._cargado_una_vez: bool = False

        self._init_ui()
        self._init_timer_vivo()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # 1. Tarjeta de filtros compacta (sin recortes en resoluciones estándar)
        card = QFrame()
        card.setObjectName("cardFrame")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(8, 6, 8, 6)
        card_lay.setSpacing(6)

        row1 = QHBoxLayout()
        row1.setSpacing(6)

        row1.addWidget(QLabel("<b>Fecha:</b>"))
        self.date_picker = QDateEdit()
        self.date_picker.setCalendarPopup(True)
        self.date_picker.setDisplayFormat("dd/MM/yyyy")
        self.date_picker.setDate(QDate.currentDate())
        self.date_picker.setFixedWidth(105)
        self.date_picker.dateChanged.connect(self._on_fecha_changed)
        row1.addWidget(self.date_picker)

        row1.addWidget(QLabel("Servicio:"))
        self.combo_servicio = QComboBox()
        self.combo_servicio.addItems(["Día Hábil (Lunes a Viernes)", "Sábado", "Domingo / Feriado"])
        self.combo_servicio.setMaximumWidth(175)
        self.combo_servicio.currentIndexChanged.connect(self.recargar)
        row1.addWidget(self.combo_servicio)

        row1.addWidget(QLabel("Itin.:"))
        if self._checkable_combo_cls is not None:
            self.combo_itinerarios = self._checkable_combo_cls(placeholder="Todos")
            self.combo_itinerarios.selectionChanged.connect(lambda _: self.recargar())
        else:
            self.combo_itinerarios = QComboBox()
            self.combo_itinerarios.addItem("Todos")
            self.combo_itinerarios.currentIndexChanged.connect(self.recargar)
        self.combo_itinerarios.setMinimumWidth(120)
        self.combo_itinerarios.setMaximumWidth(185)
        row1.addWidget(self.combo_itinerarios)

        row1.addWidget(QLabel("<b>Carga:</b>"))
        self.combo_modo_carga = QComboBox()
        self.combo_modo_carga.addItem("⏱️ En Vivo (-1h / +4h)", "vivo")
        self.combo_modo_carga.addItem("📜 Día Completo (Scroll)", "scroll")
        self.combo_modo_carga.addItem("🕒 Franja Manual", "manual")
        self.combo_modo_carga.setMaximumWidth(175)
        self.combo_modo_carga.currentIndexChanged.connect(self._on_modo_carga_changed)
        row1.addWidget(self.combo_modo_carga)

        row1.addStretch(1)

        self.btn_actualizar = QPushButton("🔄 Actualizar")
        self.btn_actualizar.clicked.connect(self.recargar)
        row1.addWidget(self.btn_actualizar)

        self.btn_exportar = QPushButton("📊 Exportar Excel")
        self.btn_exportar.setObjectName("btnSecondary")
        self.btn_exportar.clicked.connect(self._exportar_excel)
        row1.addWidget(self.btn_exportar)

        card_lay.addLayout(row1)

        # Fila 2: Franja manual, condición, filtro rápido y estado ventana
        row2 = QHBoxLayout()
        row2.setSpacing(6)

        self.lbl_franja = QLabel("Franja:")
        row2.addWidget(self.lbl_franja)
        self.txt_hora_desde = QLineEdit()
        self.txt_hora_desde.setPlaceholderText("00:00")
        self.txt_hora_desde.setFixedWidth(56)
        self.txt_hora_desde.returnPressed.connect(self.recargar)
        row2.addWidget(self.txt_hora_desde)

        self.lbl_a = QLabel("a")
        row2.addWidget(self.lbl_a)
        self.txt_hora_hasta = QLineEdit()
        self.txt_hora_hasta.setPlaceholderText("23:59")
        self.txt_hora_hasta.setFixedWidth(56)
        self.txt_hora_hasta.returnPressed.connect(self.recargar)
        row2.addWidget(self.txt_hora_hasta)

        row2.addWidget(QLabel("Cond.:"))
        self.combo_condicion = QComboBox()
        self.combo_condicion.addItem("Todos", "Todos")
        self.combo_condicion.addItem("Solo A Cargo", "A_CARGO")
        self.combo_condicion.addItem("Pasajero / Releva", "PAS_REL")
        self.combo_condicion.addItem("📄 Solo Ordenamientos", "ORDENAMIENTOS")
        self.combo_condicion.setMaximumWidth(165)
        self.combo_condicion.currentIndexChanged.connect(self.recargar)
        row2.addWidget(self.combo_condicion)

        row2.addWidget(QLabel("Filtrar:"))
        self.txt_filtro = QLineEdit()
        self.txt_filtro.setPlaceholderText("N° de tren, turno, apellido o nro. orden...")
        self.txt_filtro.setClearButtonEnabled(True)
        self.txt_filtro.returnPressed.connect(self.recargar)
        row2.addWidget(self.txt_filtro, stretch=1)

        self.lbl_ventana_info = QLabel("")
        self.lbl_ventana_info.setStyleSheet("font-weight: 600; color: #0369A1;")
        row2.addWidget(self.lbl_ventana_info)

        card_lay.addLayout(row2)
        layout.addWidget(card)

        # 2. Splitter horizontal: Izquierda = Descendente (Llegadas a PC), Derecha = Ascendente (Salidas de PC)
        self.splitter = QSplitter(Qt.Horizontal)

        # --- PANEL IZQUIERDO: SÁBANA DESCENDENTE ---
        self.grp_desc = QGroupBox("⬇️ Sábana Descendente — Llegadas a PC")
        lay_desc = QVBoxLayout(self.grp_desc)
        lay_desc.setContentsMargins(6, 6, 6, 6)
        lay_desc.setSpacing(4)

        headers_desc = [
            "TREN", "DESDE", "HASTA", "LLEGA",
            "TURNO", "VTA", "PERSONAL", "COND.", "SALE", "HORA", "OBS.",
        ]
        keys_desc = [
            "tren_display", "desde", "hasta", "hora_tramo",
            "cond_turno", "cond_vuelta", "cond_nombre", "cond_condicion",
            "cond_enlace_tren", "cond_enlace_hora", "cond_obs",
        ]
        widths_desc = [54, 48, 48, 64, 70, 34, 180, 80, 66, 54, 250]
        pers_cols_desc = set(range(4, 11))

        def _colors_desc(row_item: Dict[str, Any], col_idx: int):
            es_oscuro = obtener_tema_visual() == "oscuro"
            if col_idx in pers_cols_desc:
                alerta = row_item.get("cond_alerta", "")
                if alerta == "ORDENAMIENTO" and col_idx in (4, 6, 10):
                    return self._color_alerta(alerta, es_oscuro)
                if col_idx == 6 and alerta in ("DESCUBIERTO", "RELEVO", "CAMBIO"):
                    return self._color_alerta(alerta, es_oscuro)
                return (QColor("#16253A"), QColor("#E2E8F0")) if es_oscuro else (QColor("#EFF6FF"), QColor("#0F172A"))
            return None

        self.model_desc = BaseTableModel(headers_desc, keys_desc, conditional_colors=_colors_desc, parent=self)
        self.table_desc = QTableView()
        self.table_desc.setModel(self.model_desc)
        self._configurar_tabla(self.table_desc, widths_desc)
        self.table_desc.doubleClicked.connect(lambda idx: self._on_double_click(self.model_desc, idx))
        self.table_desc.verticalScrollBar().valueChanged.connect(self._on_scroll_desc)
        lay_desc.addWidget(self.table_desc)
        self.splitter.addWidget(self.grp_desc)

        # --- PANEL DERECHO: SÁBANA ASCENDENTE ---
        self.grp_asc = QGroupBox("⬆️ Sábana Ascendente — Salidas de PC")
        lay_asc = QVBoxLayout(self.grp_asc)
        lay_asc.setContentsMargins(6, 6, 6, 6)
        lay_asc.setSpacing(4)

        headers_asc = [
            "TREN", "SALE", "ORIG.", "DEST.",
            "PARA TREN", "EST.", "HORA EN",
            "TURNO", "VTA", "PERSONAL", "LLEGA CON", "HORA", "RELEVO / OBS.",
        ]
        keys_asc = [
            "tren_display", "hora_tramo", "desde", "hasta",
            "para_tren", "para_est", "para_hora",
            "cond_turno", "cond_vuelta", "cond_nombre",
            "cond_enlace_tren", "cond_enlace_hora", "cond_obs",
        ]
        widths_asc = [54, 64, 48, 48, 68, 42, 56, 64, 34, 180, 68, 54, 250]
        pers_cols_asc = set(range(7, 13))

        def _colors_asc(row_item: Dict[str, Any], col_idx: int):
            es_oscuro = obtener_tema_visual() == "oscuro"
            if col_idx in pers_cols_asc:
                alerta = row_item.get("cond_alerta", "")
                if alerta == "ORDENAMIENTO" and col_idx in (7, 9, 12):
                    return self._color_alerta(alerta, es_oscuro)
                if col_idx == 9 and alerta in ("DESCUBIERTO", "RELEVO", "CAMBIO"):
                    return self._color_alerta(alerta, es_oscuro)
                return (QColor("#2B1F16"), QColor("#FDE68A")) if es_oscuro else (QColor("#FFF7ED"), QColor("#0F172A"))
            return None

        self.model_asc = BaseTableModel(headers_asc, keys_asc, conditional_colors=_colors_asc, parent=self)
        self.table_asc = QTableView()
        self.table_asc.setModel(self.model_asc)
        self._configurar_tabla(self.table_asc, widths_asc)
        self.table_asc.doubleClicked.connect(lambda idx: self._on_double_click(self.model_asc, idx))
        self.table_asc.verticalScrollBar().valueChanged.connect(self._on_scroll_asc)
        lay_asc.addWidget(self.table_asc)
        self.splitter.addWidget(self.grp_asc)

        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 1)
        layout.addWidget(self.splitter, stretch=1)

        # 3. Footer unificado
        footer = QHBoxLayout()
        self.lbl_resumen = QLabel("Seleccione esta pestaña o presione Actualizar para cargar la sábana.")
        self.lbl_resumen.setStyleSheet("font-weight: 600;")
        footer.addWidget(self.lbl_resumen)
        footer.addStretch(1)

        self.btn_cargar_mas = QPushButton(f"⬇️ Cargar +{BLOQUE_SCROLL_FILAS} filas")
        self.btn_cargar_mas.setObjectName("btnSecondary")
        self.btn_cargar_mas.setVisible(False)
        self.btn_cargar_mas.clicked.connect(self._cargar_mas_ambas)
        footer.addWidget(self.btn_cargar_mas)

        self.btn_mostrar_todo = QPushButton("Mostrar todo")
        self.btn_mostrar_todo.setObjectName("btnSecondary")
        self.btn_mostrar_todo.setVisible(False)
        self.btn_mostrar_todo.clicked.connect(self._mostrar_todo_ambas)
        footer.addWidget(self.btn_mostrar_todo)

        layout.addLayout(footer)

        self._on_fecha_changed(self.date_picker.date(), recargar_auto=False)
        self._actualizar_controles_franja()

    def _configurar_tabla(self, table: QTableView, widths: List[int]) -> None:
        table.setItemDelegate(
            TrenSeparatorDelegate(lambda: obtener_tema_visual() == "oscuro", parent=table)
        )
        table.setSelectionBehavior(QTableView.SelectRows)
        table.setSelectionMode(QTableView.SingleSelection)
        table.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        table.setHorizontalScrollMode(QTableView.ScrollPerPixel)
        table.setVerticalScrollMode(QTableView.ScrollPerPixel)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        table.horizontalHeader().setStretchLastSection(False)
        table.verticalHeader().setVisible(False)
        for idx_w, w in enumerate(widths):
            table.setColumnWidth(idx_w, w)

    @staticmethod
    def _color_alerta(alerta: str, es_oscuro: bool):
        if alerta == "DESCUBIERTO":
            return (QColor("#4C1D1D"), QColor("#FCA5A5")) if es_oscuro else (QColor("#FEE2E2"), QColor("#991B1B"))
        if alerta == "RELEVO":
            return (QColor("#143322"), QColor("#6EE7B7")) if es_oscuro else (QColor("#DCFCE7"), QColor("#166534"))
        if alerta == "CAMBIO":
            return (QColor("#1E3A8A"), QColor("#93C5FD")) if es_oscuro else (QColor("#DBEAFE"), QColor("#1D4ED8"))
        if alerta == "ORDENAMIENTO":
            return (QColor("#312E81"), QColor("#C7D2FE")) if es_oscuro else (QColor("#E0E7FF"), QColor("#3730A3"))
        return None

    def _init_timer_vivo(self) -> None:
        self._timer_vivo = QTimer(self)
        self._timer_vivo.setInterval(60 * 1000)
        self._timer_vivo.timeout.connect(self._on_timer_vivo_tick)
        self._timer_vivo.start()

    def detener_timers(self) -> None:
        if hasattr(self, "_timer_vivo") and self._timer_vivo is not None:
            try:
                self._timer_vivo.stop()
            except Exception:
                pass

    def _on_timer_vivo_tick(self) -> None:
        if self.isVisible() and self.combo_modo_carga.currentData() == "vivo":
            self.recargar()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._cargado_una_vez:
            self.recargar()

    def _on_fecha_changed(self, qdate: QDate, recargar_auto: bool = True) -> None:
        dia_py = qdate.toPython().weekday()
        self.combo_servicio.blockSignals(True)
        if dia_py < 5:
            self.combo_servicio.setCurrentIndex(0)
        elif dia_py == 5:
            self.combo_servicio.setCurrentIndex(1)
        else:
            self.combo_servicio.setCurrentIndex(2)
        self.combo_servicio.blockSignals(False)
        if recargar_auto:
            self.recargar()

    def _actualizar_controles_franja(self) -> None:
        es_manual = self.combo_modo_carga.currentData() == "manual"
        for w in (self.lbl_franja, self.txt_hora_desde, self.lbl_a, self.txt_hora_hasta):
            w.setVisible(es_manual)

    def _on_modo_carga_changed(self) -> None:
        self._actualizar_controles_franja()
        self.recargar()

    def cargar_itinerarios(self, itinerarios: Optional[List[str]] = None) -> None:
        itis = itinerarios if itinerarios is not None else self.records_service.listar_itinerarios_disponibles()
        if hasattr(self.combo_itinerarios, "set_items"):
            self.combo_itinerarios.set_items(itis)

    def actualizar_tema(self) -> None:
        for tbl in (getattr(self, "table_desc", None), getattr(self, "table_asc", None)):
            if tbl is not None and tbl.viewport():
                tbl.viewport().update()

    def _obtener_itinerarios_seleccionados(self) -> Optional[List[str]]:
        if hasattr(self.combo_itinerarios, "get_checked_items"):
            sel = self.combo_itinerarios.get_checked_items()
            return sel if sel else None
        return None

    def _calcular_rango_horario(self) -> tuple[str, str, str]:
        modo = str(self.combo_modo_carga.currentData() or "vivo")
        if modo == "vivo":
            ahora = datetime.now()
            h_ini = (ahora - timedelta(hours=1)).strftime("%H:%M")
            h_fin = (ahora + timedelta(hours=4)).strftime("%H:%M")
            return h_ini, h_fin, f"⏱️ {h_ini} → {h_fin} (auto 1m)"
        if modo == "manual":
            h_ini = self.txt_hora_desde.text().strip()
            h_fin = self.txt_hora_hasta.text().strip()
            return h_ini, h_fin, f"🕒 {h_ini or '00:00'} → {h_fin or '23:59'}"
        return "", "", "📜 Día completo (scroll)"

    def recargar(self) -> None:
        self._cargado_una_vez = True
        fecha_iso = self.date_picker.date().toString("yyyy-MM-dd")
        tipo_dia = self.combo_servicio.currentText()
        itis = self._obtener_itinerarios_seleccionados()
        h_ini, h_fin, txt_ventana = self._calcular_rango_horario()
        filtro = self.txt_filtro.text().strip()
        cond = str(self.combo_condicion.currentData() or "Todos")

        self.lbl_ventana_info.setText(txt_ventana)
        self._filas_desc_all = self.records_service.generar_sabana_pc(
            fecha_target_iso=fecha_iso,
            sentido="DESC",
            tipo_dia=tipo_dia,
            itinerarios=itis,
            filtro_texto=filtro,
            hora_desde=h_ini,
            hora_hasta=h_fin,
            solo_condicion=cond,
        )
        self._filas_asc_all = self.records_service.generar_sabana_pc(
            fecha_target_iso=fecha_iso,
            sentido="ASC",
            tipo_dia=tipo_dia,
            itinerarios=itis,
            filtro_texto=filtro,
            hora_desde=h_ini,
            hora_hasta=h_fin,
            solo_condicion=cond,
        )

        modo = str(self.combo_modo_carga.currentData() or "vivo")
        if modo == "scroll":
            self._mostradas_desc = min(len(self._filas_desc_all), BLOQUE_SCROLL_FILAS)
            self._mostradas_asc = min(len(self._filas_asc_all), BLOQUE_SCROLL_FILAS)
        else:
            self._mostradas_desc = len(self._filas_desc_all)
            self._mostradas_asc = len(self._filas_asc_all)

        self.model_desc.set_data(self._filas_desc_all[: self._mostradas_desc])
        self.model_asc.set_data(self._filas_asc_all[: self._mostradas_asc])
        self._actualizar_footer()

    def _on_scroll_desc(self, value: int) -> None:
        if self._mostradas_desc >= len(self._filas_desc_all):
            return
        max_val = self.table_desc.verticalScrollBar().maximum()
        if max_val > 0 and value >= int(max_val * 0.85):
            self._mostradas_desc = min(len(self._filas_desc_all), self._mostradas_desc + BLOQUE_SCROLL_FILAS)
            self.model_desc.set_data(self._filas_desc_all[: self._mostradas_desc])
            self._actualizar_footer()

    def _on_scroll_asc(self, value: int) -> None:
        if self._mostradas_asc >= len(self._filas_asc_all):
            return
        max_val = self.table_asc.verticalScrollBar().maximum()
        if max_val > 0 and value >= int(max_val * 0.85):
            self._mostradas_asc = min(len(self._filas_asc_all), self._mostradas_asc + BLOQUE_SCROLL_FILAS)
            self.model_asc.set_data(self._filas_asc_all[: self._mostradas_asc])
            self._actualizar_footer()

    def _cargar_mas_ambas(self) -> None:
        if self._mostradas_desc < len(self._filas_desc_all):
            self._mostradas_desc = min(len(self._filas_desc_all), self._mostradas_desc + BLOQUE_SCROLL_FILAS)
            self.model_desc.set_data(self._filas_desc_all[: self._mostradas_desc])
        if self._mostradas_asc < len(self._filas_asc_all):
            self._mostradas_asc = min(len(self._filas_asc_all), self._mostradas_asc + BLOQUE_SCROLL_FILAS)
            self.model_asc.set_data(self._filas_asc_all[: self._mostradas_asc])
        self._actualizar_footer()

    def _mostrar_todo_ambas(self) -> None:
        self._mostradas_desc = len(self._filas_desc_all)
        self._mostradas_asc = len(self._filas_asc_all)
        self.model_desc.set_data(self._filas_desc_all)
        self.model_asc.set_data(self._filas_asc_all)
        self._actualizar_footer()

    def _actualizar_footer(self) -> None:
        tr_d = len({f.get("nro_tren") for f in self._filas_desc_all if f.get("nro_tren")})
        tr_a = len({f.get("nro_tren") for f in self._filas_asc_all if f.get("nro_tren")})
        descub = sum(
            1 for f in (self._filas_desc_all + self._filas_asc_all) if f.get("cond_alerta") == "DESCUBIERTO"
        )
        relevos = sum(
            1 for f in (self._filas_desc_all + self._filas_asc_all) if f.get("cond_alerta") == "RELEVO"
        )
        ords_cnt = sum(
            1 for f in (self._filas_desc_all + self._filas_asc_all) if f.get("cond_alerta") == "ORDENAMIENTO"
        )
        self.grp_desc.setTitle(
            f"⬇️ Sábana Descendente — Llegadas a PC ({tr_d} trenes | {self._mostradas_desc}/{len(self._filas_desc_all)} filas)"
        )
        self.grp_asc.setTitle(
            f"⬆️ Sábana Ascendente — Salidas de PC ({tr_a} trenes | {self._mostradas_asc}/{len(self._filas_asc_all)} filas)"
        )
        self.lbl_resumen.setText(
            f"Descendente: {tr_d} trenes  |  Ascendente: {tr_a} trenes  |  🔴 Descubiertos: {descub}  |  ⚠️ Relevos: {relevos}  |  📄 Ordenamientos: {ords_cnt}"
        )
        hay_mas = (self._mostradas_desc < len(self._filas_desc_all)) or (self._mostradas_asc < len(self._filas_asc_all))
        self.btn_cargar_mas.setVisible(hay_mas)
        self.btn_mostrar_todo.setVisible(hay_mas)

    def _on_double_click(self, model: BaseTableModel, index: QModelIndex) -> None:
        if not index.isValid():
            return
        row = model.get_row(index.row())
        if row and row.get("nro_tren"):
            self.tren_seleccionado.emit(str(row["nro_tren"]))

    def _exportar_excel(self) -> None:
        fecha_iso = self.date_picker.date().toString("yyyy-MM-dd")
        tipo_dia = self.combo_servicio.currentText()
        default_name = f"Sabana_PC_{fecha_iso}.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(self, "Exportar Sábana PC a Excel", default_name, "Excel (*.xlsx)")
        if not file_path:
            return
        try:
            self.excel_service.export_sabana_pc(
                filas_desc=self._filas_desc_all,
                filas_asc=self._filas_asc_all,
                fecha_iso=fecha_iso,
                tipo_dia=tipo_dia,
                output_path=file_path,
            )
            QMessageBox.information(
                self,
                "Exportación Exitosa",
                f"Sábana Descendente ({len(self._filas_desc_all)} filas) y Ascendente ({len(self._filas_asc_all)} filas) "
                f"exportadas correctamente en:\n{file_path}",
            )
        except Exception as ex:
            logger.error("Error exportando sábana PC a Excel: %s", ex)
            QMessageBox.critical(self, "Error de Exportación", f"No se pudo exportar la sábana:\n{ex}")
