#!/usr/bin/env python3
"""
Salty Bet GUI - A GUI version of the wrestling betting game using tkinter.
"""

import tkinter as tk
import traceback
from tkinter import ttk, messagebox, scrolledtext
from SaltyBet import (MATCH_TYPES, AlreadyRunningError, SaltyBet,
                      SaltyBetError)


class SaltyBetGUI:
    """GUI version of Salty Bet application."""

    def __init__(self):
        # Initialize the backend first: it raises AlreadyRunningError if
        # another window is using the same data file.
        self.salty_bet = SaltyBet()

        self.root = tk.Tk()
        self.root.title("Salty Bet - Wrestling Betting Game")
        self.root.geometry("800x600")
        self.root.configure(bg='#2c3e50')
        # Errors inside button callbacks would otherwise only go to stderr
        # and the click would silently do nothing.
        self.root.report_callback_exception = self.report_callback_exception

        # Show data file location
        data_location = self.salty_bet.get_data_file_location()
        print(f"Data file location: {data_location}")

        # Create main interface
        self.create_main_interface()

        # Update display
        self.update_display()

        if self.salty_bet.migrated_from:
            messagebox.showinfo(
                "User Data Moved",
                "Your user data was copied from\n"
                f"{self.salty_bet.migrated_from}\nto\n"
                f"{self.salty_bet.data_file}\n\n"
                "From now on it is saved there. The old file was left as is.")

        # Tell the user if the data file could not be loaded
        self.report_load_failure()

        # Users who are already broke (e.g. from an older version) get a
        # hand-out now instead of being stuck at 0.
        refills = self.salty_bet.refill_broke_users()
        if refills:
            saved = self.salty_bet.save_users_to_file()
            self.update_display()
            messagebox.showinfo("Bankruptcy Protection",
                                "\n".join(self.refill_lines(refills)))
            if not saved:
                self.warn_save_failed()

        # Closing the window with open bets asks first
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def on_close(self):
        """Close the app; open bets are called off (no money was taken)."""
        bets = self.salty_bet.bets
        if bets and not messagebox.askokcancel(
                "Open Bets",
                f"{len(bets)} bet(s) are open on the current match.\n\n"
                "Closing cancels the match. No WrestleBucks have been taken "
                "yet, so nobody loses anything.\n\nClose anyway?"):
            return
        self.salty_bet.cancel_match()
        self.salty_bet.close()
        self.root.destroy()

    @staticmethod
    def refill_lines(refills):
        return [
            f"💸 {name} is broke! The wrestling federation has given them "
            f"{amount} WrestleBucks to keep them in the game!\n"
            f"💰 {name} now has {balance} WrestleBucks."
            for name, amount, balance in refills
        ]

    def report_callback_exception(self, exc_type, exc_value, exc_tb):
        """Show unexpected errors from Tk callbacks instead of hiding them."""
        traceback.print_exception(exc_type, exc_value, exc_tb)
        messagebox.showerror(
            "Unexpected Error",
            f"Something went wrong:\n\n{exc_type.__name__}: {exc_value}\n\n"
            "The details were printed to the console.")

    def report_load_failure(self):
        """Warn about an unloadable data file and block saves until confirmed."""
        sb = self.salty_bet
        if not sb.load_failed:
            return
        if not sb.corrupt_backup:
            # Without a copy, "Start over" would let the next save destroy
            # the only copy of the data, so it is not offered.
            messagebox.showerror(
                "Could Not Load User Data",
                f"The data file could not be loaded:\n{sb.data_file}\n\n"
                f"{sb.load_error}\n\n"
                "A backup copy could NOT be made, so saving stays disabled "
                "for this session.\n\n"
                "Close SaltyBet, copy the data file above somewhere safe "
                "(or fix it), move it out of the way, then restart.")
        else:
            messagebox.showerror(
                "Could Not Load User Data",
                f"The data file could not be loaded:\n{sb.data_file}\n\n"
                f"{sb.load_error}\n\n"
                f"A copy of the file was saved as:\n{sb.corrupt_backup}")
            if messagebox.askyesno(
                    "Start Over?",
                    "Start with an empty user list and allow saving?\n\n"
                    "Choosing Yes means the next save replaces the data file "
                    "(the copy above is kept). Choosing No keeps the file as "
                    "it is: nothing will be saved this session."):
                sb.acknowledge_load_failure()
        self.update_status_bar()
        self.update_display()

    def update_status_bar(self):
        """Show the data file location and whether saving is enabled."""
        text = f"Data file: {self.salty_bet.get_data_file_location()}"
        if self.salty_bet.load_failed:
            text += "   (NOT SAVING: data file could not be loaded)"
        self.status_label.config(text=text)

    def warn_save_failed(self):
        """Show why the last save failed."""
        messagebox.showwarning(
            "Save Warning",
            "Could not save user data. Your progress may be lost!\n\n"
            f"{self.salty_bet.last_save_error}")

    def create_main_interface(self):
        """Create the main GUI interface."""
        # Main title
        title_frame = tk.Frame(self.root, bg='#2c3e50')
        title_frame.pack(fill='x', padx=10, pady=10)

        title_label = tk.Label(title_frame,
                               text="🥊 SALTY BET 🥊",
                               font=('Arial', 20, 'bold'),
                               fg='#e74c3c',
                               bg='#2c3e50')
        title_label.pack()

        subtitle_label = tk.Label(title_frame,
                                  text="Wrestling Betting Game",
                                  font=('Arial', 10),
                                  fg='#ecf0f1',
                                  bg='#2c3e50')
        subtitle_label.pack()

        # Create notebook for tabs with larger font
        self.notebook = ttk.Notebook(self.root)

        # Configure notebook style for larger tabs
        style = ttk.Style()
        style.configure('TNotebook.Tab', font=('Arial', 10, 'bold'))

        self.notebook.pack(fill='both', expand=True, padx=10, pady=5)

        # Create tabs
        self.create_users_tab()
        self.create_match_tab()
        self.create_betting_tab()
        self.create_resolution_tab()
        self.create_stats_tab()

        # Create status bar
        self.create_status_bar()

    def create_users_tab(self):
        """Create the users management tab."""
        users_frame = ttk.Frame(self.notebook)
        self.notebook.add(users_frame, text="👥 Users")

        # Add user section
        add_user_frame = tk.LabelFrame(users_frame,
                                       text="Add New User",
                                       font=('Arial', 10, 'bold'),
                                       bg='#34495e',
                                       fg='white')
        add_user_frame.pack(fill='x', padx=10, pady=10)

        tk.Label(add_user_frame,
                 text="User Name:",
                 bg='#34495e',
                 fg='white',
                 font=('Arial', 9)).pack(side='left', padx=5)

        self.user_name_entry = tk.Entry(add_user_frame,
                                        font=('Arial', 9),
                                        width=20)
        self.user_name_entry.pack(side='left', padx=5)

        add_user_btn = tk.Button(add_user_frame,
                                 text="Add User",
                                 command=self.add_user_gui,
                                 bg='#27ae60',
                                 fg='white',
                                 font=('Arial', 9, 'bold'))
        add_user_btn.pack(side='left', padx=5)

        # Users list section
        users_list_frame = tk.LabelFrame(users_frame,
                                         text="Current Users",
                                         font=('Arial', 10, 'bold'),
                                         bg='#34495e',
                                         fg='white')
        users_list_frame.pack(fill='both', expand=True, padx=10, pady=10)

        # Create treeview for users
        columns = ('Name', 'WrestleBucks', 'Wins', 'Losses', 'Win Rate')
        self.users_tree = ttk.Treeview(users_list_frame,
                                       columns=columns,
                                       show='headings',
                                       selectmode='browse',
                                       height=10)

        for col in columns:
            self.users_tree.heading(col, text=col)
            self.users_tree.column(col, width=120, anchor='center')

        # Scrollbar for users tree
        users_scrollbar = ttk.Scrollbar(users_list_frame,
                                        orient='vertical',
                                        command=self.users_tree.yview)
        self.users_tree.configure(yscrollcommand=users_scrollbar.set)

        delete_user_btn = tk.Button(users_list_frame,
                                    text="Delete Selected User",
                                    command=self.delete_user_gui,
                                    bg='#c0392b',
                                    fg='white',
                                    font=('Arial', 9, 'bold'))
        delete_user_btn.pack(side='bottom', anchor='e', padx=5, pady=5)

        self.users_tree.pack(side='left', fill='both', expand=True)
        users_scrollbar.pack(side='right', fill='y')

    def create_match_tab(self):
        """Create the match setup tab."""
        match_frame = ttk.Frame(self.notebook)
        self.notebook.add(match_frame, text="🥊 Match Setup")

        # Match type selection
        match_type_frame = tk.LabelFrame(match_frame,
                                         text="Select Match Type",
                                         font=('Arial', 10, 'bold'),
                                         bg='#34495e',
                                         fg='white')
        match_type_frame.pack(fill='x', padx=10, pady=10)

        self.match_type_var = tk.StringVar(value="One on One")
        match_types = list(MATCH_TYPES)

        match_type_combo = ttk.Combobox(match_type_frame,
                                        textvariable=self.match_type_var,
                                        values=match_types,
                                        state='readonly',
                                        width=20,
                                        font=('Arial', 9))
        match_type_combo.pack(padx=10, pady=5)

        # Wrestlers input section
        wrestlers_frame = tk.LabelFrame(match_frame,
                                        text="Enter Wrestlers/Teams",
                                        font=('Arial', 10, 'bold'),
                                        bg='#34495e',
                                        fg='white')
        wrestlers_frame.pack(fill='both', expand=True, padx=10, pady=10)

        # Wrestler entries frame
        self.wrestler_entries_frame = tk.Frame(wrestlers_frame, bg='#34495e')
        self.wrestler_entries_frame.pack(fill='x', padx=10, pady=10)

        # Setup / cancel buttons
        buttons_frame = tk.Frame(match_frame)
        buttons_frame.pack(pady=10)
        self.setup_match_btn = tk.Button(buttons_frame,
                                         text="Setup Match",
                                         command=self.setup_match_gui,
                                         bg='#e74c3c',
                                         fg='white',
                                         font=('Arial', 10, 'bold'))
        self.setup_match_btn.pack(side='left', padx=5)
        self.cancel_match_btn = tk.Button(buttons_frame,
                                          text="Cancel Match (No Contest)",
                                          command=self.cancel_match_gui,
                                          bg='#7f8c8d',
                                          fg='white',
                                          font=('Arial', 10, 'bold'))
        self.cancel_match_btn.pack(side='left', padx=5)

        # Current match display
        self.current_match_label = tk.Label(match_frame,
                                            text="No match set up",
                                            font=('Arial', 10),
                                            bg='#34495e',
                                            fg='#ecf0f1')
        self.current_match_label.pack(pady=10)

        # Update wrestler entries when match type changes
        match_type_combo.bind('<<ComboboxSelected>>',
                              self.update_wrestler_entries)
        self.update_wrestler_entries()

    def create_betting_tab(self):
        """Create the betting tab."""
        betting_frame = ttk.Frame(self.notebook)
        self.notebook.add(betting_frame, text="💰 Place Bets")

        # User selection
        user_frame = tk.LabelFrame(betting_frame,
                                   text="Select User",
                                   font=('Arial', 10, 'bold'),
                                   bg='#34495e',
                                   fg='white')
        user_frame.pack(fill='x', padx=10, pady=10)

        tk.Label(user_frame,
                 text="User:",
                 bg='#34495e',
                 fg='white',
                 font=('Arial', 9)).pack(side='left', padx=5)

        self.betting_user_var = tk.StringVar()
        self.betting_user_combo = ttk.Combobox(
            user_frame,
            textvariable=self.betting_user_var,
            state='readonly',
            width=20,
            font=('Arial', 9))
        self.betting_user_combo.pack(side='left', padx=5)

        # Wrestler selection
        wrestler_frame = tk.LabelFrame(betting_frame,
                                       text="Select Wrestler/Team to Bet On",
                                       font=('Arial', 10, 'bold'),
                                       bg='#34495e',
                                       fg='white')
        wrestler_frame.pack(fill='x', padx=10, pady=10)

        tk.Label(wrestler_frame,
                 text="Wrestler:",
                 bg='#34495e',
                 fg='white',
                 font=('Arial', 9)).pack(side='left', padx=5)

        self.betting_wrestler_var = tk.StringVar()
        self.betting_wrestler_combo = ttk.Combobox(
            wrestler_frame,
            textvariable=self.betting_wrestler_var,
            state='readonly',
            width=20,
            font=('Arial', 9))
        self.betting_wrestler_combo.pack(side='left', padx=5)

        # Bet amount
        amount_frame = tk.LabelFrame(betting_frame,
                                     text="Bet Amount",
                                     font=('Arial', 10, 'bold'),
                                     bg='#34495e',
                                     fg='white')
        amount_frame.pack(fill='x', padx=10, pady=10)

        tk.Label(amount_frame,
                 text="Amount:",
                 bg='#34495e',
                 fg='white',
                 font=('Arial', 9)).pack(side='left', padx=5)

        self.bet_amount_entry = tk.Entry(amount_frame,
                                         font=('Arial', 9),
                                         width=15)
        self.bet_amount_entry.pack(side='left', padx=5)

        # User's current WrestleBucks display
        self.user_money_label = tk.Label(amount_frame,
                                         text="",
                                         bg='#34495e',
                                         fg='#f39c12',
                                         font=('Arial', 9, 'bold'))
        self.user_money_label.pack(side='left', padx=10)

        # Place bet button
        place_bet_btn = tk.Button(betting_frame,
                                  text="Place Bet",
                                  command=self.place_bet_gui,
                                  bg='#27ae60',
                                  fg='white',
                                  font=('Arial', 10, 'bold'))
        place_bet_btn.pack(pady=10)

        # Current bets display
        bets_frame = tk.LabelFrame(betting_frame,
                                   text="Current Bets",
                                   font=('Arial', 10, 'bold'),
                                   bg='#34495e',
                                   fg='white')
        bets_frame.pack(fill='both', expand=True, padx=10, pady=10)

        self.bets_text = scrolledtext.ScrolledText(bets_frame,
                                                   height=8,
                                                   bg='#2c3e50',
                                                   fg='white',
                                                   font=('Arial', 9))
        self.bets_text.pack(fill='both', expand=True, padx=5, pady=5)

        # Update betting options when user changes
        self.betting_user_combo.bind('<<ComboboxSelected>>',
                                     self.update_betting_options)

    def create_resolution_tab(self):
        """Create the match resolution tab."""
        resolution_frame = ttk.Frame(self.notebook)
        self.notebook.add(resolution_frame, text="🏆 Resolve Match")

        # Winner selection
        winner_frame = tk.LabelFrame(resolution_frame,
                                     text="Select Winner",
                                     font=('Arial', 10, 'bold'),
                                     bg='#34495e',
                                     fg='white')
        winner_frame.pack(fill='x', padx=10, pady=10)

        tk.Label(winner_frame,
                 text="Winner:",
                 bg='#34495e',
                 fg='white',
                 font=('Arial', 9)).pack(side='left', padx=5)

        self.winner_var = tk.StringVar()
        self.winner_combo = ttk.Combobox(winner_frame,
                                         textvariable=self.winner_var,
                                         state='readonly',
                                         width=20,
                                         font=('Arial', 9))
        self.winner_combo.pack(side='left', padx=5)

        # Resolve match button
        resolve_btn = tk.Button(resolution_frame,
                                text="Resolve Match",
                                command=self.resolve_match_gui,
                                bg='#e74c3c',
                                fg='white',
                                font=('Arial', 10, 'bold'))
        resolve_btn.pack(pady=10)

        # Results display
        results_frame = tk.LabelFrame(resolution_frame,
                                      text="Match Results",
                                      font=('Arial', 10, 'bold'),
                                      bg='#34495e',
                                      fg='white')
        results_frame.pack(fill='both', expand=True, padx=10, pady=10)

        self.results_text = scrolledtext.ScrolledText(results_frame,
                                                      height=10,
                                                      bg='#2c3e50',
                                                      fg='white',
                                                      font=('Arial', 9))
        self.results_text.pack(fill='both', expand=True, padx=5, pady=5)

    def create_stats_tab(self):
        """Create the statistics tab."""
        stats_frame = ttk.Frame(self.notebook)
        self.notebook.add(stats_frame, text="📊 Statistics")

        # Stats display
        self.stats_text = scrolledtext.ScrolledText(stats_frame,
                                                    height=20,
                                                    bg='#2c3e50',
                                                    fg='white',
                                                    font=('Arial', 9))
        self.stats_text.pack(fill='both', expand=True, padx=10, pady=10)

        # Refresh button
        refresh_btn = tk.Button(stats_frame,
                                text="Refresh Stats",
                                command=self.update_stats_display,
                                bg='#3498db',
                                fg='white',
                                font=('Arial', 9, 'bold'))
        refresh_btn.pack(pady=5)

    def create_status_bar(self):
        """Create a status bar showing data file location."""
        status_frame = tk.Frame(self.root, bg='#34495e', height=25)
        status_frame.pack(fill='x', side='bottom')
        status_frame.pack_propagate(False)

        data_location = self.salty_bet.get_data_file_location()
        self.status_label = tk.Label(status_frame,
                                     text=f"Data file: {data_location}",
                                     bg='#34495e',
                                     fg='#ecf0f1',
                                     font=('Arial', 8))
        self.status_label.pack(side='left', padx=5, pady=2)

    def update_wrestler_entries(self, event=None):
        """Update wrestler entry fields based on selected match type."""
        # Clear existing entries
        for widget in self.wrestler_entries_frame.winfo_children():
            widget.destroy()

        # Get number of wrestlers needed
        wrestler_count = MATCH_TYPES[self.match_type_var.get()]

        # Create entry fields
        self.wrestler_entries = []
        for i in range(wrestler_count):
            frame = tk.Frame(self.wrestler_entries_frame, bg='#34495e')
            frame.pack(fill='x', pady=2)

            tk.Label(frame,
                     text=f"Wrestler/Team {i+1}:",
                     bg='#34495e',
                     fg='white',
                     font=('Arial', 9),
                     width=16).pack(side='left')

            entry = tk.Entry(frame, font=('Arial', 9), width=20)
            entry.pack(side='left', padx=5)
            self.wrestler_entries.append(entry)

    def add_user_gui(self):
        """Add a new user through the GUI."""
        try:
            name, saved = self.salty_bet.add_user(self.user_name_entry.get())
        except SaltyBetError as e:
            messagebox.showerror("Error", str(e))
            return

        self.user_name_entry.delete(0, tk.END)
        self.update_display()
        if saved:
            messagebox.showinfo("Success", f"User '{name}' added successfully!")
        else:
            self.warn_save_failed()

    def selected_user_name(self):
        """Name of the user selected in the users list, or None."""
        selection = self.users_tree.selection()
        if not selection:
            return None
        # Each row's iid is the exact user name (see update_users_display);
        # the displayed values may be converted by tk (e.g. '007' -> 7).
        return selection[0]

    def delete_user_gui(self):
        """Delete the selected user after asking for confirmation."""
        name = self.selected_user_name()
        if name is None:
            messagebox.showerror("Error", "Select a user to delete first!")
            return
        # Refuse up front (open bet, saving disabled, gone) rather than
        # asking "cannot be undone?" and then refusing anyway.
        reason = self.salty_bet.can_delete_user(name)
        if reason is not None:
            messagebox.showerror("Error", reason)
            if name not in self.salty_bet.users:
                self.update_display()
            return
        user = self.salty_bet.users[name]
        if not messagebox.askyesno(
                "Delete User",
                f"Delete user '{name}' with {user.wrestlebucks} WrestleBucks "
                f"({user.wins} wins, {user.losses} losses)?\n\n"
                "This cannot be undone.",
                icon='warning'):
            return
        try:
            saved = self.salty_bet.delete_user(name)
        except SaltyBetError as e:
            messagebox.showerror("Error", str(e))
            return

        self.update_display()
        if saved:
            messagebox.showinfo("Success", f"User '{name}' deleted.")
        else:
            self.warn_save_failed()

    def setup_match_gui(self):
        """Setup a match through the GUI."""
        wrestlers = [entry.get() for entry in self.wrestler_entries]
        try:
            self.salty_bet.setup_match(self.match_type_var.get(), wrestlers)
        except SaltyBetError as e:
            messagebox.showerror("Error", str(e))
            return
        self.update_display()
        messagebox.showinfo("Success", "Match setup successfully!")

    def cancel_match_gui(self):
        """Cancel the current match; all bets are called off."""
        if not self.salty_bet.current_match:
            messagebox.showerror("Error", "No match is currently set up!")
            return
        n = len(self.salty_bet.bets)
        if n and not messagebox.askyesno(
                "Cancel Match",
                f"Cancel the current match and call off {n} bet(s)?\n"
                "Nobody wins or loses anything."):
            return
        self.salty_bet.cancel_match()
        self.update_display()
        messagebox.showinfo("Match Cancelled",
                            "The match was cancelled. All bets are off.")

    def place_bet_gui(self):
        """Place a bet through the GUI."""
        user_name = self.betting_user_var.get()
        wrestler = self.betting_wrestler_var.get()
        amount_str = self.bet_amount_entry.get().strip()

        if not user_name or not wrestler or not amount_str:
            messagebox.showerror("Error", "Please fill in all fields!")
            return

        # Plain ASCII digits only: int() would also take "1_000" or "١٠".
        if not (amount_str.isascii() and amount_str.isdigit()):
            messagebox.showerror("Error",
                                 "Please enter a whole number, e.g. 100!")
            return
        amount = int(amount_str)

        try:
            self.salty_bet.place_bet(user_name, wrestler, amount)
        except SaltyBetError as e:
            messagebox.showerror("Error", str(e))
            return

        self.bet_amount_entry.delete(0, tk.END)
        self.update_display()
        messagebox.showinfo(
            "Success", f"Bet of {amount} WrestleBucks placed on {wrestler}!")

    def resolve_match_gui(self):
        """Resolve a match through the GUI."""
        winner = self.winner_var.get()
        if not winner:
            messagebox.showerror("Error", "Please select a winner!")
            return

        try:
            outcome = self.salty_bet.resolve_match(winner)
        except SaltyBetError as e:
            messagebox.showerror("Error", str(e))
            return

        lines = []
        for r in outcome['results']:
            if r['won']:
                lines.append(
                    f"{r['user']}: Won! Bet {r['amount']}, paid out "
                    f"{r['payout']} (net +{r['net']}). "
                    f"Total: {r['balance']} WrestleBucks")
            else:
                lines.append(
                    f"{r['user']}: Lost {r['amount']} WrestleBucks. "
                    f"Total: {r['balance']} WrestleBucks")
        if not lines:
            lines.append("No bets were placed on this match.")

        # Display results
        self.results_text.delete(1.0, tk.END)
        self.results_text.insert(tk.END, f"🏆 {winner} wins the match!\n\n")
        for line in lines:
            self.results_text.insert(tk.END, line + "\n")
        if outcome['refills']:
            self.results_text.insert(tk.END, "\n")
            for message in self.refill_lines(outcome['refills']):
                self.results_text.insert(tk.END, "\n" + message + "\n")

        self.update_display()
        if not outcome['saved']:
            self.warn_save_failed()
        messagebox.showinfo("Match Resolved", f"{winner} wins!")

    def update_betting_options(self, event=None):
        """Update betting options when user is selected."""
        user_name = self.betting_user_var.get()
        if user_name and user_name in self.salty_bet.users:
            user = self.salty_bet.users[user_name]
            text = f"Current: {user.wrestlebucks} WrestleBucks"
            pending = self.salty_bet.pending_amount(user_name)
            if pending:
                text += f" ({pending} on the open match)"
            self.user_money_label.config(text=text)
        else:
            self.user_money_label.config(text="")

        # Update wrestler options
        if self.salty_bet.current_match:
            wrestlers = self.salty_bet.current_match['wrestlers']
            self.betting_wrestler_combo['values'] = wrestlers
            # Clear selection if it's no longer valid
            if self.betting_wrestler_var.get() not in wrestlers:
                self.betting_wrestler_var.set("")
                self.betting_wrestler_combo.set("")
        else:
            self.betting_wrestler_combo['values'] = []
            # Clear displayed selection when no match
            self.betting_wrestler_var.set("")
            self.betting_wrestler_combo.set("")

    def update_display(self):
        """Update all GUI displays."""
        self.update_match_display()
        self.update_users_display()
        self.update_betting_display()
        self.update_resolution_display()
        # Ensure betting wrestler options reflect current match state
        self.update_betting_options()
        self.update_stats_display()

    def update_match_display(self):
        """Show the current match and enable the buttons that apply."""
        match = self.salty_bet.current_match
        if match:
            self.current_match_label.config(
                text=f"{match['type']}: {' vs '.join(match['wrestlers'])}")
            self.cancel_match_btn.config(state='normal')
        else:
            self.current_match_label.config(text="No match set up")
            self.cancel_match_btn.config(state='disabled')
        # A new match can't replace one that has open bets.
        self.setup_match_btn.config(
            state='disabled' if self.salty_bet.bets else 'normal')

    def update_users_display(self):
        """Update the users list display."""
        # Clear existing items
        for item in self.users_tree.get_children():
            self.users_tree.delete(item)

        # Add users
        for user_name, user in self.salty_bet.users.items():
            stats = user.get_stats()
            self.users_tree.insert(
                '',
                'end',
                iid=user_name,
                values=(stats['name'], stats['wrestlebucks'], stats['wins'],
                        stats['losses'], f"{stats['win_rate']:.1f}%"))

        # Update betting user combo
        user_names = list(self.salty_bet.users.keys())
        self.betting_user_combo['values'] = user_names
        # Clear the selection if that user was deleted
        if self.betting_user_var.get() not in self.salty_bet.users:
            self.betting_user_var.set("")
            self.betting_user_combo.set("")

    def update_betting_display(self):
        """Update the betting display."""
        # Update current bets
        self.bets_text.delete(1.0, tk.END)
        if self.salty_bet.bets:
            self.bets_text.insert(
                tk.END, "Current Bets (settled when the match is resolved):\n")
            for user_name, bet_info in self.salty_bet.bets.items():
                self.bets_text.insert(
                    tk.END,
                    f"• {user_name}: {bet_info['amount']} WrestleBucks on {bet_info['wrestler']}\n"
                )
        else:
            self.bets_text.insert(tk.END, "No bets placed yet.")

    def update_resolution_display(self):
        """Update the resolution display."""
        if self.salty_bet.current_match:
            wrestlers = self.salty_bet.current_match['wrestlers']
            self.winner_combo['values'] = wrestlers
            # Clear selection if it's no longer valid
            if self.winner_var.get() not in wrestlers:
                self.winner_var.set("")
                self.winner_combo.set("")
        else:
            self.winner_combo['values'] = []
            # Clear displayed selection when no match
            self.winner_var.set("")
            self.winner_combo.set("")

    def update_stats_display(self):
        """Update the statistics display."""
        self.stats_text.delete(1.0, tk.END)

        if not self.salty_bet.users:
            self.stats_text.insert(tk.END, "No users in the system yet.")
            return

        for user_name, user in self.salty_bet.users.items():
            stats = user.get_stats()
            self.stats_text.insert(tk.END,
                                   f"=== {stats['name']}'s Statistics ===\n")
            self.stats_text.insert(tk.END,
                                   f"WrestleBucks: {stats['wrestlebucks']}\n")
            self.stats_text.insert(tk.END, f"Wins: {stats['wins']}\n")
            self.stats_text.insert(tk.END, f"Losses: {stats['losses']}\n")
            self.stats_text.insert(tk.END,
                                   f"Win Rate: {stats['win_rate']:.1f}%\n")
            self.stats_text.insert(tk.END, "\n")

    def run(self):
        """Start the GUI application."""
        self.root.mainloop()


def main():
    try:
        app = SaltyBetGUI()
    except AlreadyRunningError as e:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Salty Bet Is Already Running", str(e))
        root.destroy()
        return 1
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
