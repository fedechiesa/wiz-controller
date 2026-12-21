"""Settings discovery panel. All widgets and clipboard access stay on Tk."""
import customtkinter as ctk
from .widgets import OptionMenu


class DiscoveryPanel(ctk.CTkFrame):
    def __init__(self, parent, app):
        super().__init__(parent, fg_color=app.panel, corner_radius=18)
        self.app, self.controller = app, app.discovery
        self.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(self, text="Descubrimiento y diagnóstico de red", font=("Segoe UI", 20, "bold")).grid(
            row=0, column=0, sticky="w", padx=24, pady=(20, 8))
        self.status = ctk.CTkLabel(self, text="", wraplength=730, justify="left")
        self.status.grid(row=1, column=0, sticky="w", padx=24, pady=5)
        controls = ctk.CTkFrame(self, fg_color="transparent")
        controls.grid(row=2, column=0, sticky="ew", padx=24, pady=6)
        self.interface_keys = {}
        self.interface = OptionMenu(controls, values=["Automático · priorizar LAN"], command=self.select)
        self.interface.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.search = app.button(controls, "Buscar bombillas", self.controller.start, width=145)
        self.search.pack(side="left", padx=4)
        self.cancel = app.button(controls, "Cancelar", self.controller.cancel, secondary=True, width=95)
        self.cancel.pack(side="left", padx=4)
        self.progress = ctk.CTkProgressBar(self, mode="indeterminate", progress_color=app.accent)
        self.progress.grid(row=3, column=0, sticky="ew", padx=24, pady=8)
        ctk.CTkLabel(self, text="Alternativa: ingresá una IP manualmente en Dispositivos de tu red y guardá.\n"
                    "Los canales con MAC conservan su identidad y rechazan una bombilla diferente en la misma IP.",
                    wraplength=730, justify="left", text_color="#979CB5").grid(row=4, column=0, sticky="w", padx=24, pady=6)
        self.devices = ctk.CTkFrame(self, fg_color="transparent")
        self.devices.grid(row=5, column=0, sticky="ew", padx=24)
        self.diagnostics = ctk.CTkTextbox(self, height=210, font=("Consolas", 11), wrap="word")
        self.diagnostics.grid(row=6, column=0, sticky="ew", padx=24, pady=12)
        app.button(self, "Copiar diagnóstico", self.copy_diagnostics, secondary=True, width=170).grid(
            row=7, column=0, sticky="w", padx=24, pady=(0, 20))
        self._device_signature = None
        self.render()

    def select(self, label):
        self.controller.selected = self.interface_keys.get(label)

    def text(self):
        report = self.controller.report
        if report:
            return self.controller.message + "\nÚltima búsqueda completada\n" + report.text()
        return self.controller.message + "\nNo se ha completado una búsqueda en esta sesión."

    def copy_diagnostics(self):
        self.app.clipboard_clear()
        self.app.clipboard_append(self.text())
        self.app.notify("Diagnóstico copiado. Incluye direcciones IP e identificadores MAC de tu red local.")

    def render(self):
        controller = self.controller
        self.status.configure(text=controller.message)
        self.search.configure(state="disabled" if controller.running or not controller.enabled else "normal")
        self.cancel.configure(state="normal" if controller.running else "disabled")
        if controller.running:
            self.progress.start()
        else:
            self.progress.stop()
            self.progress.set(0)
        labels = {"Automático · priorizar LAN": None}
        for item in controller.interfaces:
            if item.usable:
                labels[f"{item.name} · {item.address}/{item.prefix}" + (" · virtual" if item.virtual else "")] = item.key
        self.interface_keys = labels
        self.interface.configure(values=list(labels))
        self.interface.set(next((label for label, key in labels.items() if key == controller.selected), next(iter(labels))))
        self.interface.configure(state="disabled" if controller.running else "normal")
        devices = controller.report.devices if controller.report else []
        signature = (controller.running, tuple(devices), tuple((b.id, b.name, b.ip, b.mac) for b in self.app.config_data.bulbs))
        if signature != self._device_signature:
            self._device_signature = signature
            for child in self.devices.winfo_children():
                child.destroy()
            if not devices:
                ctk.CTkLabel(self.devices, text="Todavía no hay bombillas identificadas en esta búsqueda.",
                             text_color="#979CB5").pack(anchor="w", pady=5)
            for device in devices:
                row = ctk.CTkFrame(self.devices, fg_color=self.app.bg)
                row.pack(fill="x", pady=4)
                bound = next((b for b in self.app.config_data.bulbs if b.mac == device.mac), None)
                text = f"{device.ip}  ·  MAC {device.mac}\n" + (f"Vinculada: {bound.name}" if bound else "WiZ encontrada · sin vincular")
                ctk.CTkLabel(row, text=text, justify="left", font=("Segoe UI", 11)).pack(side="left", padx=10, pady=8)
                for bulb in self.app.config_data.bulbs:
                    self.app.button(row, f"Usar como {bulb.name}",
                                    lambda key=bulb.id, found=device: controller.bind(key, found),
                                    secondary=True, width=140, height=30,
                                    state="disabled" if bound or controller.running else "normal").pack(side="right", padx=4)
        self.diagnostics.configure(state="normal")
        self.diagnostics.delete("1.0", "end")
        self.diagnostics.insert("1.0", self.text())
        self.diagnostics.configure(state="disabled")
