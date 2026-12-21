"""Shared widget fixes for CustomTkinter 5.2.2."""
import customtkinter as ctk
from customtkinter.windows.widgets.scaling.scaling_tracker import ScalingTracker


class OptionMenu(ctk.CTkOptionMenu):
    def destroy(self):
        # CTk's dropdown otherwise keeps a scaling callback to a dead Tk menu.
        menu = self._dropdown_menu
        ScalingTracker.remove_widget(menu._set_scaling, menu)
        super().destroy()
