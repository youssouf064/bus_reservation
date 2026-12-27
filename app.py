import random
import uuid
import sqlite3
import qrcode
import os
from functools import wraps

from werkzeug.security import generate_password_hash, check_password_hash
from flask import Flask, render_template, request, redirect, session, send_file, abort
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

app = Flask(__name__)
app.secret_key = "secret123"


# ---------------- DATABASE ----------------

def get_db():
    db = sqlite3.connect("database.db")
    db.row_factory = sqlite3.Row
    return db


def init_db():
    db = sqlite3.connect("database.db")
    cursor = db.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT,
        password TEXT
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS bus(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        depart TEXT,
        arrivee TEXT,
        date TEXT,
        places INTEGER,
        prix INTEGER
    )
    """)

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS reservation(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        nom TEXT,
        bus_id INTEGER,
        numero_billet TEXT,
        user_id INTEGER
    )
    """)

    # Migration automatique : capacité des bus et sièges
    bus_columns = [
        row[1] for row in cursor.execute(
            "PRAGMA table_info(bus)"
        ).fetchall()
    ]

    if "capacite" not in bus_columns:
        cursor.execute(
            "ALTER TABLE bus ADD COLUMN capacite INTEGER"
        )

    reservation_columns = [
        row[1] for row in cursor.execute(
            "PRAGMA table_info(reservation)"
        ).fetchall()
    ]

    if "siege" not in reservation_columns:
        cursor.execute(
            "ALTER TABLE reservation ADD COLUMN siege INTEGER"
        )

    # Reconstitue la capacité initiale sans modifier les réservations.
    cursor.execute("""
        UPDATE bus
        SET capacite = COALESCE(places, 0) + (
            SELECT COUNT(*)
            FROM reservation
            WHERE reservation.bus_id = bus.id
        )
        WHERE capacite IS NULL
    """)

    # Empêche deux réservations d'avoir le même siège sur un bus.
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_siege_unique_par_bus
        ON reservation(bus_id, siege)
        WHERE siege IS NOT NULL
    """)

    # Migration automatique des rôles
    columns = [
        row[1] for row in cursor.execute(
            "PRAGMA table_info(users)"
        ).fetchall()
    ]

    if "role" not in columns:
        cursor.execute(
            "ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'user'"
        )

    # Sécurisation des mots de passe existants
    users = cursor.execute(
        "SELECT id, password FROM users"
    ).fetchall()

    for user_id, password in users:
        if password and not password.startswith(("scrypt:", "pbkdf2:")):
            hashed = generate_password_hash(password)
            cursor.execute(
                "UPDATE users SET password=? WHERE id=?",
                (hashed, user_id)
            )

    # Attribution du rôle administrateur au compte ID 6
    cursor.execute(
        "UPDATE users SET role='admin' WHERE id=6"
    )

    # Tous les autres comptes restent des clients
    cursor.execute(
        "UPDATE users SET role='user' WHERE id != 6"
    )

    db.commit()
    db.close()


init_db()


# ---------------- PROTECTION ADMIN ----------------

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if "user_id" not in session:
            return redirect("/login")

        db = get_db()
        user = db.execute(
            "SELECT role FROM users WHERE id=?",
            (session["user_id"],)
        ).fetchone()
        db.close()

        if user is None or user["role"] != "admin":
            abort(403)

        return f(*args, **kwargs)

    return decorated_function


# ---------------- PAGE ACCUEIL ----------------

@app.route("/")
def index():
    db = get_db()

    try:
        bus = db.execute("SELECT * FROM bus").fetchall()
        sieges_occupes = {}

        for b in bus:
            capacite = b["capacite"] or 0

            reservations = db.execute(
                "SELECT siege FROM reservation WHERE bus_id=?",
                (b["id"],)
            ).fetchall()

            occupes = {
                row["siege"]
                for row in reservations
                if row["siege"] is not None
            }

            anciens_sans_siege = sum(
                1 for row in reservations if row["siege"] is None
            )

            for numero in range(1, capacite + 1):
                if numero not in occupes and anciens_sans_siege > 0:
                    occupes.add(numero)
                    anciens_sans_siege -= 1

            sieges_occupes[b["id"]] = sorted(occupes)

        return render_template(
            "index.html",
            bus=bus,
            sieges_occupes=sieges_occupes
        )

    finally:
        db.close()


# ---------------- LOGIN ----------------

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        username = request.form["username"]
        password = request.form["password"]

        db = get_db()

        users = db.execute(
            "SELECT * FROM users WHERE username=?",
            (username,)
        ).fetchall()

        db.close()

        user = next(
            (
                u for u in users
                if check_password_hash(u["password"], password)
            ),
            None
        )

        if user:
            session.clear()
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            session["role"] = user["role"]
            return redirect("/")

        return "Identifiants incorrects"

    return render_template("login.html")


# ---------------- REGISTER ----------------

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        username = request.form["username"]
        password = request.form["password"]

        db = get_db()

        password_hash = generate_password_hash(password)

        db.execute(
            "INSERT INTO users (username, password, role) VALUES (?, ?, 'user')",
            (username, password_hash)
        )

        db.commit()

        return redirect("/login")

    return render_template("register.html")


# ---------------- LOGOUT ----------------

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/")


# ---------------- RESERVATION ----------------

@app.route("/reserve", methods=["POST"])
def reserve():

    if "user_id" not in session:
        return redirect("/login")

    nom = request.form.get("nom", "").strip()

    try:
        bus_id = int(request.form.get("bus_id", ""))
    except (ValueError, TypeError):
        return "Identifiant du bus invalide", 400

    if not nom:
        return "Le nom du voyageur est obligatoire", 400

    try:
        siege_demande = int(request.form.get("siege", ""))
    except (ValueError, TypeError):
        return "Veuillez choisir un siège valide", 400

    db = get_db()

    try:
        # Verrouille les écritures concurrentes pendant l'attribution.
        db.execute("BEGIN IMMEDIATE")

        bus = db.execute(
            "SELECT * FROM bus WHERE id=?",
            (bus_id,)
        ).fetchone()

        if bus is None:
            db.rollback()
            return "Bus introuvable", 404

        capacite = bus["capacite"]

        if capacite is None or capacite <= 0:
            db.rollback()
            return "Capacité du bus invalide", 400

        reservations = db.execute(
            """
            SELECT siege
            FROM reservation
            WHERE bus_id=?
            """,
            (bus_id,)
        ).fetchall()

        if len(reservations) >= capacite or bus["places"] <= 0:
            db.rollback()
            return "Désolé, ce bus est complet", 409

        # Siège déjà attribués.
        sieges_occupes = {
            row["siege"]
            for row in reservations
            if row["siege"] is not None
        }

        # Les anciennes réservations sans numéro de siège
        # occupent provisoirement une place dans le calcul.
        anciens_sans_siege = sum(
            1 for row in reservations if row["siege"] is None
        )

        for numero in range(1, capacite + 1):
            if numero not in sieges_occupes:
                if anciens_sans_siege > 0:
                    sieges_occupes.add(numero)
                    anciens_sans_siege -= 1

        # Vérifie le siège choisi par le voyageur.
        if siege_demande < 1 or siege_demande > capacite:
            db.rollback()
            return "Numéro de siège invalide", 400

        if siege_demande in sieges_occupes:
            db.rollback()
            return "Ce siège est déjà occupé. Choisissez-en un autre.", 409

        siege = siege_demande

        numero_billet = uuid.uuid4().hex[:10]

        db.execute(
            """
            INSERT INTO reservation
            (nom, bus_id, numero_billet, user_id, siege)
            VALUES (?, ?, ?, ?, ?)
            """,
            (nom, bus_id, numero_billet, session["user_id"], siege)
        )

        # Recalcule les places restantes à partir des réservations.
        db.execute(
            """
            UPDATE bus
            SET places = ?
            WHERE id = ?
            """,
            (capacite - len(reservations) - 1, bus_id)
        )

        db.commit()

    except sqlite3.IntegrityError:
        db.rollback()
        return "Ce siège est déjà réservé. Réessaie.", 409

    except Exception:
        db.rollback()
        raise

    finally:
        db.close()

    # Création du QR code et du billet PDF après validation.
    qr_data = (
        f"Billet:{numero_billet} | "
        f"Nom:{nom} | Siège:{siege}"
    )

    qr = qrcode.make(qr_data)
    qr_path = os.path.abspath(f"qr_{numero_billet}.png")
    qr.save(qr_path)

    pdf_path = os.path.abspath(f"billet_{numero_billet}.pdf")

    c = canvas.Canvas(pdf_path, pagesize=letter)

    c.setFont("Helvetica-Bold", 18)
    c.drawString(200, 750, "SEME TRANSPORT")

    c.setFont("Helvetica", 12)
    c.drawString(100, 700, f"Numéro billet : {numero_billet}")
    c.drawString(100, 680, f"Nom : {nom}")
    c.drawString(100, 660, f"Départ : {bus['depart']}")
    c.drawString(100, 640, f"Arrivée : {bus['arrivee']}")
    c.drawString(100, 620, f"Date : {bus['date']}")
    c.drawString(100, 600, f"Siège : {siege}")
    c.drawString(100, 580, f"Montant : {bus['prix']} MRU")

    c.drawImage(qr_path, 400, 600, width=120, height=120)

    c.save()

    return send_file(pdf_path, as_attachment=True)


# ---------------- HISTORY ----------------

@app.route("/history")
def history():

    if "user_id" not in session:
        return redirect("/login")

    db = get_db()

    try:
        reservations = db.execute(
            """
            SELECT
                r.id,
                r.nom,
                r.bus_id,
                r.numero_billet,
                r.siege,
                b.depart,
                b.arrivee,
                b.date,
                b.prix
            FROM reservation r
            LEFT JOIN bus b ON b.id = r.bus_id
            WHERE r.user_id = ?
            ORDER BY r.id DESC
            """,
            (session["user_id"],)
        ).fetchall()

        return render_template("history.html", reservations=reservations)

    finally:
        db.close()


# ---------------- ADMIN ----------------

@app.route("/admin")
@admin_required
def admin():
    db = get_db()
    bus = db.execute("SELECT * FROM bus").fetchall()
    return render_template("admin.html", bus=bus)


# ---------------- ADD BUS ----------------

@app.route("/add_bus", methods=["POST"])
@admin_required
def add_bus():

    depart = request.form.get("depart", "").strip()
    arrivee = request.form.get("arrivee", "").strip()
    date = request.form.get("date", "").strip()

    try:
        places = int(request.form.get("places", "0"))
        prix = int(request.form.get("prix", "0"))
    except (ValueError, TypeError):
        return "Nombre de places ou prix invalide", 400

    if not depart or not arrivee or not date:
        return "Tous les champs sont obligatoires", 400

    if places <= 0 or prix < 0:
        return "Le nombre de places doit être positif et le prix non négatif", 400

    db = get_db()

    db.execute(
        """INSERT INTO bus
        (depart, arrivee, date, places, prix, capacite)
        VALUES (?, ?, ?, ?, ?, ?)""",
        (depart, arrivee, date, places, prix, places)
    )

    db.commit()

    return redirect("/admin")


# ---------------- DELETE BUS ----------------

@app.route("/delete_bus/<int:id>", methods=["POST"])
@admin_required
def delete_bus(id):

    db = get_db()

    try:
        bus = db.execute(
            "SELECT id FROM bus WHERE id=?",
            (id,)
        ).fetchone()

        if bus is None:
            return "Bus introuvable", 404

        reservations = db.execute(
            "SELECT COUNT(*) FROM reservation WHERE bus_id=?",
            (id,)
        ).fetchone()[0]

        if reservations > 0:
            return "Suppression refusée : ce bus possède des réservations.", 409

        db.execute("DELETE FROM bus WHERE id=?", (id,))
        db.commit()

        return redirect("/admin")

    finally:
        db.close()


# ---------------- RUN ----------------

if __name__ == "__main__":
    app.run(debug=True)
