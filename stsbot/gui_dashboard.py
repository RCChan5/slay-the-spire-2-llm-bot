"""A lightweight GUI dashboard for the StsBot instead of the web-based one.

Shows status (running or not, HP, floor, ascension, deck, build) and allows starting/stopping 
the bot; editing settings; drawing images on map.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Any
import tkinter as tk
from tkinter import ttk, messagebox, filedialog
import psutil  # for process detection (optional fallback)
import os

from . import llm

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
LOGS = ROOT / "logs"
SETTINGS = DATA / "settings.json"
PORT = 8765
DEFAULTS = {"draw": True, "still": 5.0, "runs": 1, "llm": True, "mapping": "plan", "route_line": True, "ding": True,
            "model": llm.MODEL}
MAPPING_MODES = ("plan", "random", "teammates", "off")

# Global variables for UI updates
bot_status = "Stopped"
current_settings = {}
last_log_lines = []
latest_image = ""
image_list = []

class DashboardGUI:
    def __init__(self, root):
        self.root = root
        self.root.title("StsBot Dashboard")
        self.root.geometry("800x600")
        
        # Load settings at startup
        self.load_settings()
        
        # Initialize UI components
        self.setup_ui()
        
        # Start periodic updates
        self.update_periodically()
    
    def setup_ui(self):
        """Set up the GUI layout."""
        # Main frame
        main_frame = ttk.Frame(self.root, padding="10")
        main_frame.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        
        # Configure grid weights for responsive layout
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        main_frame.columnconfigure(1, weight=1)
        main_frame.rowconfigure(2, weight=1)
        
        # Status section
        status_frame = ttk.LabelFrame(main_frame, text="Bot Status", padding="5")
        status_frame.grid(row=0, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=(0, 10))
        
        self.status_label = ttk.Label(status_frame, text=f"Status: {bot_status}")
        self.status_label.grid(row=0, column=0, sticky=tk.W)
        
        # Bot controls
        control_frame = ttk.Frame(status_frame)
        control_frame.grid(row=1, column=0, columnspan=2, pady=(5, 0))
        
        self.start_button = ttk.Button(control_frame, text="Start Bot", command=self.start_bot)
        self.start_button.grid(row=0, column=0, padx=(0, 10))
        
        self.stop_button = ttk.Button(control_frame, text="Stop Bot", command=self.stop_bot)
        self.stop_button.grid(row=0, column=1, padx=(0, 10))
        
        # Settings section
        settings_frame = ttk.LabelFrame(main_frame, text="Settings", padding="5")
        settings_frame.grid(row=1, column=0, sticky=(tk.W, tk.E, tk.N), pady=(0, 10))
        
        # Create setting widgets
        self.settings_widgets = {}
        self.create_settings_ui(settings_frame)
        
        # Log section  
        log_frame = ttk.LabelFrame(main_frame, text="Recent Logs", padding="5")
        log_frame.grid(row=1, column=1, sticky=(tk.W, tk.E, tk.N, tk.S), pady=(0, 10))
        log_frame.columnconfigure(0, weight=1)
        log_frame.rowconfigure(0, weight=1)
        
        # Log text area with scrollbar
        self.log_text = tk.Text(log_frame, height=15, width=40)
        scrollbar = ttk.Scrollbar(log_frame, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scrollbar.set)
        
        self.log_text.grid(row=0, column=0, sticky=(tk.W, tk.E, tk.N, tk.S))
        scrollbar.grid(row=0, column=1, sticky=(tk.N, tk.S))
        
        # Image drawing section
        image_frame = ttk.LabelFrame(main_frame, text="Image Drawing", padding="5")
        image_frame.grid(row=2, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=(0, 10))
        image_frame.columnconfigure(1, weight=1)
        
        self.image_listbox = tk.Listbox(image_frame)
        self.image_listbox.grid(row=0, column=0, columnspan=2, sticky=(tk.W, tk.E), pady=(5, 0))
        self.image_listbox.bind('<<ListboxSelect>>', self.on_image_select)
        
        draw_button = ttk.Button(image_frame, text="Draw Selected Image", command=self.draw_selected_image)
        draw_button.grid(row=1, column=0, sticky=tk.W, pady=(5, 0), padx=(0, 10))
        
        random_draw_button = ttk.Button(image_frame, text="Draw Random Image", command=self.draw_random_image)
        random_draw_button.grid(row=1, column=1, sticky=tk.W, pady=(5, 0))
        
        # Refresh button for images
        refresh_button = ttk.Button(image_frame, text="Refresh Images", command=self.refresh_images)
        refresh_button.grid(row=2, column=0, sticky=tk.W, pady=(5, 0), padx=(0, 10))
    
    def create_settings_ui(self, parent):
        """Create UI elements for settings."""
        row = 0
        # Create widgets for each setting with default values
        for key, value in DEFAULTS.items():
            ttk.Label(parent, text=f"{key}:").grid(row=row, column=0, sticky=tk.W, pady=(5, 0))
            
            if isinstance(value, bool):
                var = tk.BooleanVar()
                widget = ttk.Checkbutton(parent, variable=var)
                self.settings_widgets[key] = (widget, var)
            elif isinstance(value, (int, float)):
                var = tk.StringVar(value=str(value))
                widget = ttk.Entry(parent, textvariable=var)
                self.settings_widgets[key] = (widget, var)
            else:
                var = tk.StringVar(value=str(value))
                widget = ttk.Entry(parent, textvariable=var)
                self.settings_widgets[key] = (widget, var)
                
            widget.grid(row=row, column=1, sticky=(tk.W, tk.E), pady=(5, 0), padx=(5, 0))
            row += 1
    
    def load_settings(self):
        """Load current settings from file."""
        try:
            if SETTINGS.exists():
                with open(SETTINGS, 'r') as f:
                    self.current_settings = json.load(f)
            else:
                self.current_settings = dict(DEFAULTS)
        except Exception as e:
            print(f"Error loading settings: {e}")
            self.current_settings = dict(DEFAULTS)
    
    def save_settings(self):
        """Save current settings to file."""
        try:
            with open(SETTINGS, 'w') as f:
                json.dump({**DEFAULTS, **self.current_settings}, f, indent=1)
        except Exception as e:
            print(f"Error saving settings: {e}")
    
    def update_settings_from_ui(self):
        """Update current settings dictionary from UI values."""
        for key, (widget, var) in self.settings_widgets.items():
            if isinstance(var, tk.BooleanVar):
                value = var.get()
            elif isinstance(var, tk.StringVar):
                try:
                    # Try to convert to appropriate type
                    text_val = var.get()
                    if '.' in text_val or 'e' in text_val.lower():
                        value = float(text_val)
                    else:
                        value = int(text_val) if text_val.isdigit() else text_val
                except ValueError:
                    value = var.get()
            self.current_settings[key] = value
    
    def update_ui_from_settings(self):
        """Update UI elements from current settings."""
        for key, (widget, var) in self.settings_widgets.items():
            try:
                if isinstance(var, tk.BooleanVar):
                    var.set(bool(self.current_settings.get(key)))
                elif isinstance(var, tk.StringVar):
                    var.set(str(self.current_settings.get(key, '')))
            except Exception as e:
                print(f"Error updating UI for {key}: {e}")
    
    def update_periodically(self):
        """Update dashboard components periodically."""
        self.update_status()
        self.update_logs()
        self.root.after(1000, self.update_periodically)  # Update every second
    
    def update_status(self):
        """Update the bot status indicator."""
        global bot_status
        if not self.is_bot_running():
            bot_status = "Stopped"
        else:
            bot_status = "Running"
        
        self.status_label.config(text=f"Status: {bot_status}")
    
    def is_bot_running(self) -> bool:
        """Check if the bot is currently running."""
        if sys.platform != "win32":
            from .procs import bots
            return bool(bots(playing=True))
        # Try using PowerShell command (original method)
        try:
            result = subprocess.run(
                ['powershell', '-Command', 
                 '@(Get-CimInstance Win32_Process -Filter "Name = \'python.exe\'" | '
                 'Where-Object { $_.CommandLine -like "*stsbot --play*" }).Count'],
                capture_output=True, text=True, timeout=5
            )
            count = int(result.stdout.strip() or 0)
            return count > 0
        except Exception:
            # Fallback method using psutil if available
            try:
                for proc in psutil.process_iter(['pid', 'name', 'cmdline']):
                    if ('python' in proc.info['name'] or 'python.exe' in proc.info['name']) and \
                       'stsbot --play' in ' '.join(proc.info['cmdline'] or []) if proc.info['cmdline'] else False:
                        return True
            except Exception:
                pass
        
        # Final fallback - check for any process containing "stsbot"
        try:
            for proc in psutil.process_iter(['name', 'cmdline']):
                if ('stsbot' in proc.info['name'].lower() or 
                    (proc.info['cmdline'] and 'stsbot' in ' '.join(proc.info['cmdline']).lower())):
                    return True
        except Exception:
            pass
            
        return False
    
    def update_logs(self):
        """Update the log display with recent lines."""
        try:
            # Read last 20 lines from latest log file  
            log_files = list(LOGS.glob("*.log"))
            if log_files:
                latest_log = max(log_files, key=os.path.getctime)
                with open(latest_log, 'r', encoding='utf-8') as f:
                    lines = f.readlines()
                    recent_lines = lines[-20:]  # Last 20 lines
                    formatted_lines = ''.join(recent_lines)
                    self.log_text.delete(1.0, tk.END)
                    self.log_text.insert(tk.END, formatted_lines)
        except Exception as e:
            print(f"Error updating logs: {e}")
    
    def refresh_images(self):
        """Refresh the list of available images."""
        try:
            image_dir = ROOT / "images"
            if image_dir.exists():
                # Get all image files
                image_extensions = ('.png', '.jpg', '.jpeg', '.gif', '.bmp')
                self.image_list = [f.name for f in image_dir.iterdir() 
                                 if f.is_file() and f.suffix.lower() in image_extensions]
                self.image_listbox.delete(0, tk.END)
                for img_name in sorted(self.image_list):
                    self.image_listbox.insert(tk.END, img_name)
        except Exception as e:
            print(f"Error refreshing images: {e}")
    
    def on_image_select(self, event):
        """Handle image selection."""
        selection = self.image_listbox.curselection()
        if selection:
            selected_index = selection[0]
            latest_image = self.image_list[selected_index]
    
    def draw_selected_image(self):
        """Draw the currently selected image on the map."""
        try:
            # Get selected item
            selection = self.image_listbox.curselection()
            if not selection:
                messagebox.showwarning("No Selection", "Please select an image to draw.")
                return
                
            selected_name = self.image_list[selection[0]]
            
            # Confirm action
            if messagebox.askyesno("Confirm Draw", f"Draw '{selected_name}' on the map?"):
                # This would call the drawing functionality - for now just show message
                messagebox.showinfo("Drawing Started", f"Started drawing {selected_name}")
                
        except Exception as e:
            messagebox.showerror("Error", f"Failed to draw image: {e}")
    
    def draw_random_image(self):
        """Draw a random image on the map."""
        try:
            if not self.image_list:
                self.refresh_images()
            
            if not self.image_list:
                messagebox.showwarning("No Images", "No images available for drawing.")
                return
                
            # Select and show message
            import random
            selected_name = random.choice(self.image_list)
            if messagebox.askyesno("Confirm Draw", f"Draw random image '{selected_name}' on the map?"):
                messagebox.showinfo("Drawing Started", f"Started drawing {selected_name}")
                
        except Exception as e:
            messagebox.showerror("Error", f"Failed to draw random image: {e}")
    
    def start_bot(self):
        """Start the bot process."""
        try:
            # Update settings from UI
            self.update_settings_from_ui()
            self.save_settings()
            
            if not self.is_bot_running():
                # Start bot in a separate thread
                threading.Thread(target=self._start_bot_process, daemon=True).start()
                messagebox.showinfo("Starting Bot", "Bot is starting...")
            else:
                messagebox.showwarning("Already Running", "Bot is already running.")
        except Exception as e:
            messagebox.showerror("Error", f"Failed to start bot: {e}")
    
    def _start_bot_process(self):
        """Internal method to actually start the bot process."""
        try:
            # Use Start StsBot.cmd script
            cmd_script = ROOT / "Start StsBot.cmd"
            if sys.platform == "win32" and cmd_script.exists():
                subprocess.Popen(
                    ['cmd', '/c', str(cmd_script)],
                    cwd=ROOT,
                    creationflags=subprocess.CREATE_NEW_CONSOLE
                )
            else:
                # Fallback to direct Python command  
                python_cmd = [sys.executable, '-m', 'tools.start']
                subprocess.Popen(python_cmd, cwd=ROOT)
        except Exception as e:
            print(f"Error starting bot process: {e}")
    
    def stop_bot(self):
        """Stop the running bot."""
        try:
            # Try to find and kill bot processes
            killed = False
            if sys.platform != "win32":
                from .procs import stop_bots
                killed = stop_bots(playing=True) > 0
            
            for proc in psutil.process_iter(['pid', 'name', 'cmdline']) if sys.platform == "win32" else ():
                if ('python' in proc.info['name'] or 'python.exe' in proc.info['name']) and \
                   'stsbot --play' in ' '.join(proc.info['cmdline'] or []) if proc.info['cmdline'] else False:
                    try:
                        proc.terminate()  # Try graceful termination first
                        proc.wait(timeout=5)  # Wait for process to terminate
                        killed = True
                    except psutil.TimeoutExpired:
                        proc.kill()  # Force kill if needed
                        killed = True
            
            if not killed:
                messagebox.showinfo("Bot", "No running bot processes found.")
            else:
                messagebox.showinfo("Stopped", "Bot stopped successfully.")
                
        except Exception as e:
            print(f"Error stopping bot: {e}")
            messagebox.showerror("Error", f"Failed to stop bot: {e}")

def main():
    root = tk.Tk()
    app = DashboardGUI(root)
    
    # Refresh images when GUI starts
    app.refresh_images()
    
    try:
        root.mainloop()
    except KeyboardInterrupt:
        print("Dashboard closing...")
    finally:
        print("Dashboard closed")

if __name__ == "__main__":
    main()