import random
import uuid
import sqlite3
import qrcode
import os

from flask import Flask, render_template, request, redirect, session, send_file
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

    db.commit()
    db.close()


init_db()


# ---------------- PAGE ACCUEIL ----------------

@app.route("/")
def index():
    db = get_db()
    bus = db.execute("SELECT * FROM bus").fetchall()
    return render_template("index.html", bus=bus)


# ---------------- LOGIN ----------------

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        username = request.form["username"]
        password = request.form["password"]

        db = get_db()

        user = db.execute(
            "SELECT * FROM users WHERE username=? AND password=?",
            (username, password)
        ).fetchone()

        if user:
            session["user_id"] = user["id"]
            session["username"] = user["username"]
            return redirect("/")

        else:
            return "Identifiants incorrects"

    return render_template("login.html")


# ---------------- REGISTER ----------------

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        username = request.form["username"]
        password = request.form["password"]

        db = get_db()

        db.execute(
            "INSERT INTO users (username, password) VALUES (?, ?)",
            (username, password)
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

    nom = request.form["nom"]
    bus_id = request.form["bus_id"]

    db = get_db()
    cursor = db.cursor()

    cursor.execute(
        "SELECT * FROM bus WHERE id=?",
        (bus_id,)
    )

    bus = cursor.fetchone()

    if bus is None:
        return "<h3>Bus introuvable</h3>"

    if bus["places"] <= 0:
        return "<h3>Désolé ce bus est complet</h3>"

    numero_billet = str(uuid.uuid4())[:8]

    siege = random.randint(1, 40)

    qr_data = f"Billet:{numero_billet} | Nom:{nom}"

    qr = qrcode.make(qr_data)

    qr_path = f"qr_{numero_billet}.png"
    qr.save(qr_path)

    cursor.execute(
        "INSERT INTO reservation (nom, bus_id, numero_billet, user_id) VALUES (?, ?, ?, ?)",
        (nom, bus_id, numero_billet, session["user_id"])
    )

    cursor.execute(
        "UPDATE bus SET places = places - 1 WHERE id=?",
        (bus_id,)
    )

    db.commit()

    pdf_path = f"billet_{numero_billet}.pdf"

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

    reservations = db.execute(
        "SELECT * FROM reservation WHERE user_id=?",
        (session["user_id"],)
    ).fetchall()

    return render_template("history.html", reservations=reservations)


# ---------------- ADMIN ----------------

@app.route("/admin")
def admin():
    db = get_db()
    bus = db.execute("SELECT * FROM bus").fetchall()
    return render_template("admin.html", bus=bus)


# ---------------- ADD BUS ----------------

@app.route("/add_bus", methods=["POST"])
def add_bus():

    depart = request.form["depart"]
    arrivee = request.form["arrivee"]
    date = request.form["date"]
    places = request.form["places"]
    prix = request.form["prix"]

    db = get_db()

    db.execute(
        "INSERT INTO bus (depart, arrivee, date, places, prix) VALUES (?, ?, ?, ?, ?)",
        (depart, arrivee, date, places, prix)
    )

    db.commit()

    return redirect("/admin")


# ---------------- DELETE BUS ----------------

@app.route("/delete_bus/<int:id>")
def delete_bus(id):

    db = get_db()

    db.execute(
        "DELETE FROM bus WHERE id=?",
        (id,)
    )

    db.commit()

    return redirect("/admin")


# ---------------- RUN ----------------

if __name__ == "__main__":
    app.run(debug=True)
