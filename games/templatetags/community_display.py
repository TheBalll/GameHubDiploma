from django import template

from games.services.community_access import visible_game_cover


register = template.Library()
register.filter("visible_game_cover", visible_game_cover)
