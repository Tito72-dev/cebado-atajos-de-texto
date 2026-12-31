"""
Cebado - App de escritorio para Windows (Python + CustomTkinter + keyboard).

Reemplaza atajos (por ejemplo: ;gmail + Espacio) por un texto guardado en cualquier
ventana de Windows. No registra historial de escritura: solo mantiene en memoria
la palabra actual hasta el siguiente separador o reemplazo.
"""

from __future__ import annotations

import ctypes
import json
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from typing import Any

import customtkinter as ctk
import keyboard

try:
    from PIL import Image
except ImportError:  # pragma: no cover - respaldo si Pillow no está instalado
    Image = None

# Carpeta donde vive el .exe (si está compilado) o main.py (si se ejecuta como script)
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

DATA_FILE = BASE_DIR / "atajos.json"
ICON_PNG_CANDIDATES = [
    BASE_DIR / "icono_mate.png",
    BASE_DIR / "assets" / "icono_mate.png",
]
ICON_ICO_PATH = BASE_DIR / "icono_mate.ico"

# Constantes de portapapeles Unicode en Windows (ctypes)
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

# Atajos iniciales si atajos.json todavía no existe
DEFAULT_ATAJOS: list[dict[str, str]] = [
    {
        "nombre": "Correo personal",
        "atajo": ";gmail",
        "reemplazo": "ejemplo@gmail.com",
    },
    {
        "nombre": "Saludo rápido",
        "atajo": ";hola",
        "reemplazo": "Hola, ¿cómo estás? Te escribo por...",
    },
]

# Teclas que se consideran separadores de palabra
SEPARADORES = {"enter", "tab", "esc", "left", "right", "up", "down", "home", "end"}


def _configurar_app_user_model_id() -> None:
    """Separa el proceso en la barra de tareas de Windows para mostrar su propio ícono."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Tito.Cebado.Desktop.1"
        )
    except (AttributeError, OSError):
        pass


class TextExpanderEngine:
    """Motor de escucha global de teclado y reemplazo de atajos."""

    def __init__(self, get_atajos_fn, on_error_fn=None) -> None:
        self._get_atajos_fn = get_atajos_fn
        self._on_error_fn = on_error_fn

        self._lock = threading.Lock()
        self._buffer: list[str] = []
        self._activo: bool = True
        self._is_replacing: bool = False
        self._hook: Any = None

    @property
    def activo(self) -> bool:
        """Indica si el reemplazo global está activo."""
        return self._activo

    def set_activo(self, value: bool) -> None:
        """Activa o pausa el motor y limpia el buffer actual."""
        with self._lock:
            self._activo = value
            self._buffer.clear()

    def iniciar(self) -> None:
        """Registra el hook global de teclado."""
        if self._hook is not None:
            return
        self._hook = keyboard.hook(self._on_key_event, suppress=False)

    def detener(self) -> None:
        """Limpia el hook global al cerrar la app."""
        if self._hook is not None:
            try:
                keyboard.unhook(self._hook)
            except (OSError, RuntimeError, ValueError):
                pass
            self._hook = None

    def _on_key_event(self, event: keyboard.KeyboardEvent) -> None:
        if event.event_type != keyboard.KEY_DOWN:
            return

        with self._lock:
            if not self._activo or self._is_replacing:
                return

            name = (event.name or "").lower()

            # Borrar último carácter del buffer actual
            if name == "backspace":
                if self._buffer:
                    self._buffer.pop()
                return

            # Espacio: evaluar si el buffer coincide con un atajo
            if name == "space":
                palabra = "".join(self._buffer)
                self._buffer.clear()
                atajo_obj = self._buscar_atajo(palabra)
                if atajo_obj is not None:
                    self._is_replacing = True
                    threading.Thread(
                        target=self._ejecutar_reemplazo,
                        args=(atajo_obj["atajo"], atajo_obj["reemplazo"]),
                        daemon=True,
                    ).start()
                return

            # Cualquier otro separador reinicia la palabra actual
            if name in SEPARADORES:
                self._buffer.clear()
                return

            # Caracteres imprimibles y símbolos (evita modificadores)
            if event.name and len(event.name) == 1 and name not in {"ctrl", "alt", "shift"}:
                self._buffer.append(event.name)

    def _buscar_atajo(self, palabra: str) -> dict[str, str] | None:
        if not palabra:
            return None
        palabra_norm = palabra.lower()
        for item in self._get_atajos_fn():
            if item["atajo"].lower() == palabra_norm:
                return item
        return None

    def _ejecutar_reemplazo(self, atajo: str, reemplazo: str) -> None:
        try:
            # Pausa breve para que el espacio termine de procesarse en la app destino
            time.sleep(0.03)

            # Borra el atajo + el espacio que disparó el reemplazo
            cantidad_borrar = len(atajo) + 1
            for _ in range(cantidad_borrar):
                keyboard.send("backspace")
                time.sleep(0.008)

            # Soltar modificadores por si el usuario escribió con Shift/AltGr
            for mod in ("shift", "ctrl", "alt"):
                try:
                    keyboard.release(mod)
                except (OSError, RuntimeError, ValueError):
                    pass

            if not reemplazo:
                return

            # Normalizar saltos de línea para Windows
            texto_normalizado = reemplazo.replace("\r\n", "\n").replace("\n", "\r\n")

            if self._copiar_portapapeles_win32(texto_normalizado):
                time.sleep(0.04)
                keyboard.press_and_release("ctrl+v")
                time.sleep(0.10)
            else:
                keyboard.write(reemplazo, delay=0.006)
        except (OSError, RuntimeError, ValueError) as exc:
            if self._on_error_fn:
                self._on_error_fn(str(exc))
        finally:
            with self._lock:
                self._buffer.clear()
                self._is_replacing = False

    def _copiar_portapapeles_win32(self, texto: str) -> bool:
        """Copia texto UTF-16LE al portapapeles de Windows usando ctypes."""
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        kernel32.GlobalAlloc.restype = ctypes.c_void_p
        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]

        data = (texto + "\x00").encode("utf-16-le")
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not h_mem:
            return False

        ptr = kernel32.GlobalLock(h_mem)
        if not ptr:
            kernel32.GlobalFree(h_mem)
            return False

        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(h_mem)

        abierto = False
        for _ in range(5):
            if user32.OpenClipboard(None):
                abierto = True
                break
            time.sleep(0.015)

        if not abierto:
            kernel32.GlobalFree(h_mem)
            return False

        try:
            user32.EmptyClipboard()
            if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                kernel32.GlobalFree(h_mem)
                return False
            # Tras SetClipboardData exitoso, Windows es dueño del bloque
            h_mem = None
            return True
        finally:
            user32.CloseClipboard()
            if h_mem:
                kernel32.GlobalFree(h_mem)


class CebadoApp(ctk.CTk):
    """Ventana principal de la aplicación Cebado."""

    def __init__(self) -> None:
        super().__init__()

        self.tema_actual = "Dark"
        ctk.set_appearance_mode(self.tema_actual)
        ctk.set_default_color_theme("blue")

        self.title("Cebado")
        self.geometry("920x560")
        self.minsize(760, 460)

        self.icon_image: ctk.CTkImage | None = None
        self._cargar_icono()

        self.atajos: list[dict[str, str]] = self._cargar_atajos()
        self.selected_index: int | None = 0 if self.atajos else None
        self.is_creating_new: bool = False

        self.engine = TextExpanderEngine(
            get_atajos_fn=lambda: list(self.atajos),
            on_error_fn=self._reportar_error_motor,
        )

        self._construir_ui()
        self._refrescar_lista()
        self._cargar_editor_desde_seleccion()

        try:
            self.engine.iniciar()
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showwarning(
                "Permisos de teclado",
                "No se pudo activar la escucha global de teclado en Cebado.\n"
                "En Windows, probá ejecutar como administrador.\n\n"
                f"Detalle: {exc}",
            )
            self.engine.set_activo(False)
            self._actualizar_estado_ui()

        self.protocol("WM_DELETE_WINDOW", self._al_cerrar)

    # ------------------------------------------------------------------
    # Ícono de ventana, barra de tareas y encabezado
    # ------------------------------------------------------------------
    def _cargar_icono(self) -> None:
        png_path = next((path for path in ICON_PNG_CANDIDATES if path.exists()), None)

        if Image is not None and png_path is not None:
            try:
                pil_img = Image.open(png_path).convert("RGBA")
                self.icon_image = ctk.CTkImage(
                    light_image=pil_img,
                    dark_image=pil_img,
                    size=(34, 34),
                )
                pil_img.save(
                    ICON_ICO_PATH,
                    format="ICO",
                    sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (256, 256)],
                )
            except (OSError, ValueError):
                self.icon_image = None

        if ICON_ICO_PATH.exists():
            ico_str = str(ICON_ICO_PATH)
            for fn in (
                lambda: self.iconbitmap(ico_str),
                lambda: self.wm_iconbitmap(ico_str),
            ):
                try:
                    fn()
                except tk.TclError:
                    pass
            self.after(150, lambda: self._reaplicar_icono_barra(ico_str))

    def _reaplicar_icono_barra(self, ico_str: str) -> None:
        """Refuerza el ícono en la barra de tareas tras inicializar CustomTkinter."""
        try:
            self.iconbitmap(default=ico_str)
        except tk.TclError:
            try:
                self.iconbitmap(ico_str)
            except tk.TclError:
                pass

    # ------------------------------------------------------------------
    # Persistencia JSON
    # ------------------------------------------------------------------
    def _cargar_atajos(self) -> list[dict[str, str]]:
        if not DATA_FILE.exists():
            self._guardar_atajos_en_disco(DEFAULT_ATAJOS)
            return [dict(item) for item in DEFAULT_ATAJOS]

        try:
            contenido = DATA_FILE.read_text(encoding="utf-8")
            datos = json.loads(contenido)
            if not isinstance(datos, list):
                return []
            limpios: list[dict[str, str]] = []
            for item in datos:
                if isinstance(item, dict):
                    nombre = str(item.get("nombre", "")).strip()
                    atajo = str(item.get("atajo", "")).strip()
                    reemplazo = str(item.get("reemplazo", ""))
                    if atajo and not any(ch.isspace() for ch in atajo):
                        limpios.append(
                            {
                                "nombre": nombre or atajo,
                                "atajo": atajo,
                                "reemplazo": reemplazo,
                            }
                        )
            return limpios
        except (OSError, json.JSONDecodeError, TypeError, ValueError) as exc:
            messagebox.showerror(
                "Error al leer atajos.json",
                f"No se pudo cargar atajos.json. Se usará una lista vacía.\n\n{exc}",
            )
            return []

    def _guardar_atajos_en_disco(self, datos: list[dict[str, str]]) -> None:
        DATA_FILE.write_text(
            json.dumps(datos, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ------------------------------------------------------------------
    # Construcción de interfaz
    # ------------------------------------------------------------------
    def _construir_ui(self) -> None:
        self.grid_columnconfigure(0, weight=2, minsize=300)
        self.grid_columnconfigure(1, weight=3, minsize=400)
        self.grid_rowconfigure(1, weight=1)

        # Barra superior: logo, título, estado, Pausar/Reanudar y tema Claro/Oscuro
        top_frame = ctk.CTkFrame(self, corner_radius=8)
        top_frame.grid(row=0, column=0, columnspan=2, sticky="ew", padx=12, pady=(12, 8))
        top_frame.grid_columnconfigure(1, weight=1)

        header_left = ctk.CTkFrame(top_frame, fg_color="transparent")
        header_left.grid(row=0, column=0, padx=(12, 16), pady=10, sticky="w")

        if self.icon_image is not None:
            ctk.CTkLabel(header_left, text="", image=self.icon_image).pack(
                side="left", padx=(0, 10)
            )

        ctk.CTkLabel(
            header_left,
            text="Cebado",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(side="left")

        self.lbl_estado = ctk.CTkLabel(
            top_frame,
            text="Estado: ● Activo",
            font=ctk.CTkFont(size=13, weight="bold"),
            text_color="#2ecc71",
        )
        self.lbl_estado.grid(row=0, column=1, padx=8, pady=10, sticky="w")

        actions_top = ctk.CTkFrame(top_frame, fg_color="transparent")
        actions_top.grid(row=0, column=2, padx=12, pady=10, sticky="e")

        self.btn_toggle = ctk.CTkButton(
            actions_top,
            text="Pausar",
            width=110,
            command=self._toggle_activo,
        )
        self.btn_toggle.pack(side="left", padx=(0, 8))

        self.btn_tema = ctk.CTkButton(
            actions_top,
            text="Tema: Claro",
            width=115,
            fg_color="#3a3f47",
            hover_color="#2b2f36",
            command=self._alternar_tema,
        )
        self.btn_tema.pack(side="left")

        # Panel izquierdo: buscador, lista y botón + Nuevo atajo
        left_frame = ctk.CTkFrame(self)
        left_frame.grid(row=1, column=0, sticky="nsew", padx=(12, 6), pady=(0, 12))
        left_frame.grid_rowconfigure(1, weight=1)
        left_frame.grid_columnconfigure(0, weight=1)

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refrescar_lista())
        entry_buscar = ctk.CTkEntry(
            left_frame,
            placeholder_text="Buscar atajo o nombre...",
            textvariable=self.search_var,
        )
        entry_buscar.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 8))

        self.scroll_lista = ctk.CTkScrollableFrame(left_frame, label_text="Atajos guardados")
        self.scroll_lista.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 8))
        self.scroll_lista.grid_columnconfigure(0, weight=1)

        btn_nuevo = ctk.CTkButton(
            left_frame,
            text="+ Nuevo atajo",
            command=self._nuevo_atajo,
        )
        btn_nuevo.grid(row=2, column=0, sticky="ew", padx=10, pady=(0, 10))

        # Panel derecho: formulario de edición
        right_frame = ctk.CTkFrame(self)
        right_frame.grid(row=1, column=1, sticky="nsew", padx=(6, 12), pady=(0, 12))
        right_frame.grid_columnconfigure(0, weight=1)
        right_frame.grid_rowconfigure(5, weight=1)

        ctk.CTkLabel(right_frame, text="Nombre", anchor="w").grid(
            row=0, column=0, sticky="ew", padx=14, pady=(12, 4)
        )
        self.entry_nombre = ctk.CTkEntry(right_frame, placeholder_text="Ej: Correo personal")
        self.entry_nombre.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 10))

        ctk.CTkLabel(right_frame, text="Cuando escribo", anchor="w").grid(
            row=2, column=0, sticky="ew", padx=14, pady=(0, 4)
        )
        self.entry_atajo = ctk.CTkEntry(right_frame, placeholder_text="Ej: ;gmail")
        self.entry_atajo.grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 10))

        ctk.CTkLabel(right_frame, text="Se reemplaza por", anchor="w").grid(
            row=4, column=0, sticky="ew", padx=14, pady=(0, 4)
        )
        self.txt_reemplazo = ctk.CTkTextbox(right_frame, wrap="word")
        self.txt_reemplazo.grid(row=5, column=0, sticky="nsew", padx=14, pady=(0, 12))

        actions_frame = ctk.CTkFrame(right_frame, fg_color="transparent")
        actions_frame.grid(row=6, column=0, sticky="ew", padx=14, pady=(0, 14))
        actions_frame.grid_columnconfigure((0, 1), weight=1)

        self.btn_guardar = ctk.CTkButton(
            actions_frame,
            text="Guardar",
            command=self._guardar_atajo,
        )
        self.btn_guardar.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.btn_borrar = ctk.CTkButton(
            actions_frame,
            text="Borrar",
            fg_color="#b71c1c",
            hover_color="#8e0000",
            command=self._borrar_atajo,
        )
        self.btn_borrar.grid(row=0, column=1, sticky="ew", padx=(6, 0))

    # ------------------------------------------------------------------
    # Acciones de UI
    # ------------------------------------------------------------------
    def _alternar_tema(self) -> None:
        if self.tema_actual == "Dark":
            self.tema_actual = "Light"
            self.btn_tema.configure(text="Tema: Oscuro")
        else:
            self.tema_actual = "Dark"
            self.btn_tema.configure(text="Tema: Claro")

        ctk.set_appearance_mode(self.tema_actual)
        self._refrescar_lista()

    def _toggle_activo(self) -> None:
        nuevo_estado = not self.engine.activo
        self.engine.set_activo(nuevo_estado)
        self._actualizar_estado_ui()

    def _actualizar_estado_ui(self) -> None:
        if self.engine.activo:
            self.lbl_estado.configure(text="Estado: ● Activo", text_color="#2ecc71")
            self.btn_toggle.configure(text="Pausar")
        else:
            self.lbl_estado.configure(text="Estado: ● Pausado", text_color="#c62828")
            self.btn_toggle.configure(text="Reanudar")

    def _refrescar_lista(self) -> None:
        for widget in self.scroll_lista.winfo_children():
            widget.destroy()

        filtro = self.search_var.get().strip().lower()
        encontrados = 0
        es_oscuro = self.tema_actual == "Dark"

        for idx, item in enumerate(self.atajos):
            texto_busqueda = f"{item['nombre']} {item['atajo']} {item['reemplazo']}".lower()
            if filtro and filtro not in texto_busqueda:
                continue

            encontrados += 1
            seleccionado = not self.is_creating_new and idx == self.selected_index

            card_bg = ("#1f3a52" if es_oscuro else "#dce9f5") if seleccionado else "transparent"
            card = ctk.CTkFrame(
                self.scroll_lista,
                fg_color=card_bg,
                border_width=1,
                border_color="#1f6aa5" if seleccionado else "#555555",
            )
            card.grid(row=idx, column=0, sticky="ew", pady=4, padx=2)
            card.grid_columnconfigure(0, weight=1)

            resumen = item["reemplazo"].replace("\n", " ")
            if len(resumen) > 55:
                resumen = resumen[:55] + "..."

            titulo_card = f"{item['nombre']}  ({item['atajo']})"
            hover_bg = "#2b2b2b" if es_oscuro else "#e5e5e5"
            text_fg = "#ffffff" if es_oscuro else "#111111"
            btn = ctk.CTkButton(
                card,
                text=f"{titulo_card}\n{resumen}",
                anchor="w",
                fg_color="transparent",
                hover_color=hover_bg,
                text_color=text_fg,
                command=lambda i=idx: self._seleccionar_atajo(i),
            )
            btn.grid(row=0, column=0, sticky="ew", padx=6, pady=4)

        if encontrados == 0:
            ctk.CTkLabel(
                self.scroll_lista,
                text="No hay atajos que coincidan.",
                text_color="gray",
            ).grid(row=0, column=0, pady=16)

    def _seleccionar_atajo(self, index: int) -> None:
        self.selected_index = index
        self.is_creating_new = False
        self._cargar_editor_desde_seleccion()
        self._refrescar_lista()

    def _nuevo_atajo(self) -> None:
        self.is_creating_new = True
        self.selected_index = None
        self.entry_nombre.delete(0, "end")
        self.entry_atajo.delete(0, "end")
        self.txt_reemplazo.delete("1.0", "end")
        self.entry_nombre.focus_set()
        self.btn_borrar.configure(state="disabled")
        self._refrescar_lista()

    def _cargar_editor_desde_seleccion(self) -> None:
        self.entry_nombre.delete(0, "end")
        self.entry_atajo.delete(0, "end")
        self.txt_reemplazo.delete("1.0", "end")

        if self.selected_index is None or not 0 <= self.selected_index < len(self.atajos):
            self.btn_borrar.configure(state="disabled")
            return

        item = self.atajos[self.selected_index]
        self.entry_nombre.insert(0, item["nombre"])
        self.entry_atajo.insert(0, item["atajo"])
        self.txt_reemplazo.insert("1.0", item["reemplazo"])
        self.btn_borrar.configure(state="normal")

    def _guardar_atajo(self) -> None:
        nombre = self.entry_nombre.get().strip()
        atajo = self.entry_atajo.get().strip()
        reemplazo = self.txt_reemplazo.get("1.0", "end-1c")

        # Validaciones requeridas
        if not atajo:
            messagebox.showwarning(
                "Atajo inválido",
                "El campo 'Cuando escribo' no puede estar vacío.",
            )
            return

        if any(ch.isspace() for ch in atajo):
            messagebox.showwarning("Atajo inválido", "El atajo no puede contener espacios.")
            return

        atajo_lower = atajo.lower()
        for idx, item in enumerate(self.atajos):
            if not self.is_creating_new and idx == self.selected_index:
                continue
            if item["atajo"].lower() == atajo_lower:
                messagebox.showwarning(
                    "Atajo repetido",
                    f"Ya existe un atajo igual a '{item['atajo']}'.",
                )
                return

        if not nombre:
            nombre = atajo

        nuevo_item = {
            "nombre": nombre,
            "atajo": atajo,
            "reemplazo": reemplazo,
        }

        if self.is_creating_new or self.selected_index is None:
            self.atajos.append(nuevo_item)
            self.selected_index = len(self.atajos) - 1
            self.is_creating_new = False
        else:
            self.atajos[self.selected_index] = nuevo_item

        try:
            self._guardar_atajos_en_disco(self.atajos)
        except (OSError, TypeError, ValueError) as exc:
            messagebox.showerror("Error al guardar", f"No se pudo guardar atajos.json:\n{exc}")
            return

        self._refrescar_lista()
        self.btn_borrar.configure(state="normal")
        messagebox.showinfo("Guardado", "El atajo se guardó correctamente.")

    def _borrar_atajo(self) -> None:
        if self.selected_index is None or not 0 <= self.selected_index < len(self.atajos):
            return

        item = self.atajos[self.selected_index]
        confirmar = messagebox.askyesno(
            "Confirmar borrado",
            f"¿Querés borrar el atajo '{item['atajo']}' ({item['nombre']})?",
        )
        if not confirmar:
            return

        del self.atajos[self.selected_index]

        try:
            self._guardar_atajos_en_disco(self.atajos)
        except (OSError, TypeError, ValueError) as exc:
            messagebox.showerror("Error al guardar", f"No se pudo actualizar atajos.json:\n{exc}")
            return

        self.selected_index = 0 if self.atajos else None
        self.is_creating_new = False
        self._refrescar_lista()
        self._cargar_editor_desde_seleccion()

    def _reportar_error_motor(self, detalle: str) -> None:
        self.after(0, lambda: messagebox.showerror("Error de reemplazo", detalle))

    def _al_cerrar(self) -> None:
        self.engine.detener()
        self.destroy()


if __name__ == "__main__":
    _configurar_app_user_model_id()
    app = CebadoApp()
    app.mainloop()