from flask import Blueprint, render_template

games_bp = Blueprint('games', __name__)


@games_bp.route('/minecraft')
def minecraft_page():
    return render_template('minecraft.html')


@games_bp.route('/satisfactory')
def satisfactory_page():
    return render_template('satisfactory.html')


@games_bp.route('/assetto-corsa')
@games_bp.route('/openlane')
def assetto_corsa_page():
    return render_template('assetto_corsa.html')
