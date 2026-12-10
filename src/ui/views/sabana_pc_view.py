"""Vistas de Sábana Descendente (Llegadas a PC) y Sábana Ascendente (Salidas de PC).

Replica la sábana operativa de Excel usando los datos vivos de SQLite con:
- Modo En Vivo (-1h / +4h desde la hora actual, auto-actualizable cada 60s).
- Modo Día Completo con carga progresiva por scroll (bloques de 60 filas) para evitar bloqueos.
- Modo Franja Horaria Manual.
- Coloreado diferenciado por bloque CONDUCTOR (celeste) y GUARDA (durazno), alertas de cobertura
  y exportación directa a Excel (.xlsx) con ambas sábanas.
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
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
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
    """Sub-vista operativa de Sábana Descendente (llegadas a PC) o Ascendente (salidas de PC)."""

    tren_seleccionado = Signal(str)

    def __init__(
        self,
        records_service: RecordsService,
        excel_service: ExcelService,
        sentido: str = "DESC",
        checkable_combo_cls=None,
        parent=None,
    ):
        super().__init__(parent)
        self.records_service = records_service
        self.excel_service = excel_service
        self.sentido = "ASC" if str(sentido).upper() == "ASC" else "DESC"
        self._checkable_combo_cls = checkable_combo_cls

        self._todas_las_filas: List[Dict[str, Any]] = []
        self._filas_mostradas: int = 0
        self._cargado_una_vez: bool = False

        self._init_ui()
        self._init_timer_vivo()

    def _init_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # 1. Tarjeta de filtros y modo de carga
        card = QFrame()
        card.setObjectName("cardFrame")
        card_lay = QVBoxLayout(card)
        card_lay.setContentsMargins(10, 8, 10, 8)
        card_lay.setSpacing(8)

        # Fila 1: Fecha, Servicio, Itinerarios, Modo de carga
        row1 = QHBoxLayout()
        row1.setSpacing(8)

        row1.addWidget(QLabel("<b>Fecha:</b>"))
        self.date_picker = QDateEdit()
        self.date_picker.setCalendarPopup(True)
        self.date_picker.setDisplayFormat("dd/MM/yyyy")
        self.date_picker.setDate(QDate.currentDate())
        self.date_picker.dateChanged.connect(self._on_fecha_changed)
        row1.addWidget(self.date_picker)

        row1.addWidget(QLabel("Servicio:"))
        self.combo_servicio = QComboBox()
        self.combo_servicio.addItems(["Día Hábil (Lunes a Viernes)", "Sábado", "Domingo / Feriado"])
        self.combo_servicio.currentIndexChanged.connect(self.recargar)
        row1.addWidget(self.combo_servicio)

        row1.addWidget(QLabel("Itinerarios:"))
        if self._checkable_combo_cls is not None:
            self.combo_itinerarios = self._checkable_combo_cls(placeholder="Todos los itinerarios")
            self.combo_itinerarios.selectionChanged.connect(lambda _: self.recargar())
        else:
            self.combo_itinerarios = QComboBox()
            self.combo_itinerarios.addItem("Todos los itinerarios")
            self.combo_itinerarios.currentIndexChanged.connect(self.recargar)
        self.combo_itinerarios.setMinimumWidth(190)
        row1.addWidget(self.combo_itinerarios)

        row1.addWidget(QLabel("<b>Carga:</b>"))
        self.combo_modo_carga = QComboBox()
        self.combo_modo_carga.addItem("⏱️ En Vivo (-1h / +4h)", "vivo")
        self.combo_modo_carga.addItem("📜 Día Completo (Scroll progresivo)", "scroll")
        self.combo_modo_carga.addItem("🕒 Franja Horaria Manual", "manual")
        self.combo_modo_carga.currentIndexChanged.connect(self._on_modo_carga_changed)
        row1.addWidget(self.combo_modo_carga)

        row1.addStretch(1)

        self.btn_actualizar = QPushButton("🔄 Actualizar")
        self.btn_actualizar.clicked.connect(self.recargar)
        row1.addWidget(self.btn_actualizar)

        self.btn_exportar = QPushButton("📊 Exportar a Excel")
        self.btn_exportar.setObjectName("btnSecondary")
        self.btn_exportar.clicked.connect(self._exportar_excel)
        row1.addWidget(self.btn_exportar)

        card_lay.addLayout(row1)

        # Fila 2: Franja horaria manual, filtro rápido, condición y estado ventana
        row2 = QHBoxLayout()
        row2.setSpacing(8)

        self.lbl_franja = QLabel("Franja:")
        row2.addWidget(self.lbl_franja)
        self.txt_hora_desde = QLineEdit()
        self.txt_hora_desde.setPlaceholderText("00:00")
        self.txt_hora_desde.setFixedWidth(62)
        self.txt_hora_desde.returnPressed.connect(self.recargar)
        row2.addWidget(self.txt_hora_desde)

        self.lbl_a = QLabel("a")
        row2.addWidget(self.lbl_a)
        self.txt_hora_hasta = QLineEdit()
        self.txt_hora_hasta.setPlaceholderText("23:59")
        self.txt_hora_hasta.setFixedWidth(62)
        self.txt_hora_hasta.returnPressed.connect(self.recargar)
        row2.addWidget(self.txt_hora_hasta)

        row2.addWidget(QLabel("Condición:"))
        self.combo_condicion = QComboBox()
        self.combo_condicion.addItem("Todos (A Cargo / Pas. / Rel.)", "Todos")
        self.combo_condicion.addItem("Solo A Cargo", "A_CARGO")
        self.combo_condicion.addItem("Solo Pasajero / Releva", "PAS_REL")
        self.combo_condicion.currentIndexChanged.connect(self.recargar)
        row2.addWidget(self.combo_condicion)

        row2.addWidget(QLabel("Filtrar:"))
        self.txt_filtro = QLineEdit()
        self.txt_filtro.setPlaceholderText("N° de tren, turno o apellido...")
        self.txt_filtro.setClearButtonEnabled(True)
        self.txt_filtro.returnPressed.connect(self.recargar)
        row2.addWidget(self.txt_filtro, stretch=2)

        self.lbl_ventana_info = QLabel("")
        self.lbl_ventana_info.setStyleSheet("font-weight: 600; color: #0369A1;")
        row2.addWidget(self.lbl_ventana_info)

        card_lay.addLayout(row2)
        layout.addWidget(card)

        # 2. Tabla principal
        if self.sentido == "DESC":
            headers = [
                "TREN", "DESDE", "HASTA", "LLEGA",
                "TURNO (C)", "VTA", "CONDUCTOR", "COND.", "SALE", "HORA", "OBS. CONDUCTOR",
                "TURNO (G)", "VTA", "GUARDA", "COND.", "SALE", "HORA", "OBS. GUARDA",
            ]
            keys = [
                "tren_display", "desde", "hasta", "hora_tramo",
                "cond_turno", "cond_vuelta", "cond_nombre", "cond_condicion", "cond_enlace_tren", "cond_enlace_hora", "cond_obs",
                "gda_turno", "gda_vuelta", "gda_nombre", "gda_condicion", "gda_enlace_tren", "gda_enlace_hora", "gda_obs",
            ]
            cond_cols = set(range(4, 11))
            gda_cols = set(range(11, 18))
            col_cond_nom, col_gda_nom = 6, 13
            widths = [72, 62, 62, 62, 82, 42, 165, 68, 86, 58, 175, 82, 42, 165, 68, 86, 58, 175]
        else:
            headers = [
                "TREN", "SALE", "ORIGEN", "DESTINO",
                "PARA TREN", "EST.", "HORA EN",
                "TURNO (C)", "VTA", "CONDUCTOR", "LLEGA CON", "HORA", "RELEVO (C)",
                "TURNO (G)", "VTA", "GUARDA", "LLEGA CON", "HORA", "RELEVO (G)",
            ]
            keys = [
                "tren_display", "hora_tramo", "desde", "hasta",
                "para_tren", "para_est", "para_hora",
                "cond_turno", "cond_vuelta", "cond_nombre", "cond_enlace_tren", "cond_enlace_hora", "cond_obs",
                "gda_turno", "gda_vuelta", "gda_nombre", "gda_enlace_tren", "gda_enlace_hora", "gda_obs",
            ]
            cond_cols = set(range(7, 13))
            gda_cols = set(range(13, 19))
            col_cond_nom, col_gda_nom = 9, 15
            widths = [72, 62, 62, 68, 80, 52, 68, 82, 42, 165, 82, 58, 175, 82, 42, 165, 82, 58, 175]

        def _conditional_colors(row_item: Dict[str, Any], col_idx: int):
            es_oscuro = obtener_tema_visual() == "oscuro"
            if col_idx in cond_cols:
                alerta = row_item.get("cond_alerta", "")
                if col_idx == col_cond_nom and alerta in ("DESCUBIERTO", "RELEVO", "CAMBIO", "ORDENAMIENTO"):
                    return self._color_alerta(alerta, es_oscuro)
                return (QColor("#16253A"), QColor("#E2E8F0")) if es_oscuro else (QColor("#EFF6FF"), QColor("#0F172A"))
            if col_idx in gda_cols:
                alerta = row_item.get("gda_alerta", "")
                if col_idx == col_gda_nom and alerta in ("DESCUBIERTO", "RELEVO", "CAMBIO", "ORDENAMIENTO"):
                    return self._color_alerta(alerta, es_oscuro)
                return (QColor("#2B1F16"), QColor("#FDE68A")) if es_oscuro else (QColor("#FFF7ED"), QColor("#0F172A"))
            return None

        self.model = BaseTableModel(headers, keys, conditional_colors=_conditional_colors, parent=self)
        self.table = QTableView()
        self.table.setModel(self.model)
        self.table.setItemDelegate(
            TrenSeparatorDelegate(lambda: obtener_tema_visual() == "oscuro", parent=self.table)
        )
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.verticalHeader().setVisible(False)
        for idx_w, w in enumerate(widths):
            self.table.setColumnWidth(idx_w, w)
        self.table.doubleClicked.connect(self._on_double_click)
        self.table.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)
        layout.addWidget(self.table, stretch=1)

        # 3. Barra de resumen y carga progresiva
        footer = QHBoxLayout()
        self.lbl_resumen = QLabel("Haga clic en Actualizar o seleccione esta pestaña para cargar la sábana.")
        self.lbl_resumen.setStyleSheet("font-weight: 600;")
        footer.addWidget(self.lbl_resumen)
        footer.addStretch(1)

        self.btn_cargar_mas = QPushButton(f"⬇️ Cargar +{BLOQUE_SCROLL_FILAS} filas")
        self.btn_cargar_mas.setObjectName("btnSecondary")
        self.btn_cargar_mas.setVisible(False)
        self.btn_cargar_mas.clicked.connect(self._cargar_siguiente_bloque)
        footer.addWidget(self.btn_cargar_mas)

        self.btn_mostrar_todo = QPushButton("Mostrar todo")
        self.btn_mostrar_todo.setObjectName("btnSecondary")
        self.btn_mostrar_todo.setVisible(False)
        self.btn_mostrar_todo.clicked.connect(self._mostrar_todas_las_filas)
        footer.addWidget(self.btn_mostrar_todo)

        layout.addLayout(footer)

        # Inicializar estado de servicio y controles de franja
        self._on_fecha_changed(self.date_picker.date(), recargar_auto=False)
        self._actualizar_controles_franja()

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
        if hasattr(self, "table"):
            self.table.viewport().update()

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
            return h_ini, h_fin, f"⏱️ Ventana en vivo: {h_ini} → {h_fin} (actualiza cada 1 min)"
        if modo == "manual":
            h_ini = self.txt_hora_desde.text().strip()
            h_fin = self.txt_hora_hasta.text().strip()
            return h_ini, h_fin, f"🕒 Franja manual: {h_ini or '00:00'} → {h_fin or '23:59'}"
        return "", "", "📜 Día completo (carga progresiva al desplazar)"

    def recargar(self) -> None:
        self._cargado_una_vez = True
        fecha_iso = self.date_picker.date().toString("yyyy-MM-dd")
        tipo_dia = self.combo_servicio.currentText()
        itis = self._obtener_itinerarios_seleccionados()
        h_ini, h_fin, txt_ventana = self._calcular_rango_horario()
        filtro = self.txt_filtro.text().strip()
        cond = str(self.combo_condicion.currentData() or "Todos")

        self.lbl_ventana_info.setText(txt_ventana)
        self._todas_las_filas = self.records_service.generar_sabana_pc(
            fecha_target_iso=fecha_iso,
            sentido=self.sentido,
            tipo_dia=tipo_dia,
            itinerarios=itis,
            filtro_texto=filtro,
            hora_desde=h_ini,
            hora_hasta=h_fin,
            solo_condicion=cond,
        )

        modo = str(self.combo_modo_carga.currentData() or "vivo")
        if modo == "scroll" and len(self._todas_las_filas) > BLOQUE_SCROLL_FILAS:
            self._filas_mostradas = BLOQUE_SCROLL_FILAS
        else:
            self._filas_mostradas = len(self._todas_las_filas)

        self.model.set_data(self._todas_las_filas[: self._filas_mostradas])
        self._actualizar_footer()

    def _on_scroll_changed(self, value: int) -> None:
        if self._filas_mostradas >= len(self._todas_las_filas):
            return
        sb = self.table.verticalScrollBar()
        max_val = sb.maximum()
        if max_val > 0 and value >= int(max_val * 0.85):
            self._cargar_siguiente_bloque()

    def _cargar_siguiente_bloque(self) -> None:
        if self._filas_mostradas >= len(self._todas_las_filas):
            return
        nuevo_limite = min(len(self._todas_las_filas), self._filas_mostradas + BLOQUE_SCROLL_FILAS)
        self._filas_mostradas = nuevo_limite
        self.model.set_data(self._todas_las_filas[: self._filas_mostradas])
        self._actualizar_footer()

    def _mostrar_todas_las_filas(self) -> None:
        self._filas_mostradas = len(self._todas_las_filas)
        self.model.set_data(self._todas_las_filas)
        self._actualizar_footer()

    def _actualizar_footer(self) -> None:
        total_filas = len(self._todas_las_filas)
        trenes_unicos = len({f.get("nro_tren") for f in self._todas_las_filas if f.get("nro_tren")})
        descubiertos = sum(
            (1 if f.get("cond_alerta") == "DESCUBIERTO" else 0)
            + (1 if f.get("gda_alerta") == "DESCUBIERTO" else 0)
            for f in self._todas_las_filas
        )
        relevos = sum(
            (1 if f.get("cond_alerta") == "RELEVO" else 0)
            + (1 if f.get("gda_alerta") == "RELEVO" else 0)
            for f in self._todas_las_filas
        )
        sentido_txt = "Llegadas a PC (Descendente)" if self.sentido == "DESC" else "Salidas de PC (Ascendente)"
        self.lbl_resumen.setText(
            f"{sentido_txt}: {trenes_unicos} trenes  |  Mostrando {self._filas_mostradas} de {total_filas} filas"
            f"  |  🔴 Descubiertos: {descubiertos}  |  ⚠️ Relevos: {relevos}"
        )
        hay_mas = self._filas_mostradas < total_filas
        self.btn_cargar_mas.setVisible(hay_mas)
        self.btn_mostrar_todo.setVisible(hay_mas)

    def _on_double_click(self, index: QModelIndex) -> None:
        if not index.isValid():
            return
        row = self.model.get_row(index.row())
        if row and row.get("nro_tren"):
            self.tren_seleccionado.emit(str(row["nro_tren"]))

    def _exportar_excel(self) -> None:
        fecha_iso = self.date_picker.date().toString("yyyy-MM-dd")
        tipo_dia = self.combo_servicio.currentText()
        itis = self._obtener_itinerarios_seleccionados()
        h_ini, h_fin, _ = self._calcular_rango_horario()
        filtro = self.txt_filtro.text().strip()
        cond = str(self.combo_condicion.currentData() or "Todos")

        default_name = f"Sabana_PC_{fecha_iso}.xlsx"
        file_path, _ = QFileDialog.getSaveFileName(self, "Exportar Sábanas PC a Excel", default_name, "Excel (*.xlsx)")
        if not file_path:
            return
        try:
            filas_desc = self.records_service.generar_sabana_pc(
                fecha_target_iso=fecha_iso,
                sentido="DESC",
                tipo_dia=tipo_dia,
                itinerarios=itis,
                filtro_texto=filtro,
                hora_desde=h_ini,
                hora_hasta=h_fin,
                solo_condicion=cond,
            )
            filas_asc = self.records_service.generar_sabana_pc(
                fecha_target_iso=fecha_iso,
                sentido="ASC",
                tipo_dia=tipo_dia,
                itinerarios=itis,
                filtro_texto=filtro,
                hora_desde=h_ini,
                hora_hasta=h_fin,
                solo_condicion=cond,
            )
            self.excel_service.export_sabana_pc(
                filas_desc=filas_desc,
                filas_asc=filas_asc,
                fecha_iso=fecha_iso,
                tipo_dia=tipo_dia,
                output_path=file_path,
            )
            QMessageBox.information(
                self,
                "Exportación Exitosa",
                f"Sábana Descendente ({len(filas_desc)} filas) y Ascendente ({len(filas_asc)} filas) "
                f"exportadas correctamente en:\n{file_path}",
            )
        except Exception as ex:
            logger.error("Error exportando sábana PC a Excel: %s", ex)
            QMessageBox.critical(self, "Error de Exportación", f"No se pudo exportar la sábana:\n{ex}")
