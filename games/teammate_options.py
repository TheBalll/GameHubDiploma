from django.db import models


MIN_TEAM_SIZE = 2
MAX_TEAM_SIZE = 12


class RoleCategory(models.TextChoices):
    GENERAL = "general", "General"
    RPG = "rpg", "RPG & MMORPG"
    TACTICAL = "tactical", "FPS & Tactical Games"
    MOBA = "moba", "MOBA"
    STRATEGY = "strategy", "Strategy & RTS"
    SURVIVAL = "survival", "Survival & Crafting"
    RACING = "racing", "Racing"
    SPORTS = "sports", "Sports"
    SIMULATION = "simulation", "Simulation"
    ADVENTURE = "adventure", "Adventure"
    SANDBOX = "sandbox", "Sandbox & Creative"
    PARTY = "party", "Party & Casual"
    LEADERSHIP = "leadership", "Team Leadership"
    FIGHTING = "fighting", "Fighting Games"


Category = RoleCategory
ROLES = {
    "general_player": ("General Player", "Take part wherever the team needs a player.", (Category.GENERAL, Category.PARTY)),
    "flex": ("Flex", "Swap between roles as the team needs change.", (Category.GENERAL, Category.PARTY)),
    "all_rounder": ("All-Rounder", "Help with a mix of tasks across the session.", (Category.GENERAL,)),
    "tank": ("Tank", "Draw enemy attention and protect the team.", (Category.RPG,)),
    "healer": ("Healer", "Restore allies' health and keep them in the game.", (Category.RPG,)),
    "dps": ("DPS", "Focus on dealing damage to enemies.", (Category.RPG,)),
    "support": ("Support", "Help allies with protection, supplies or useful abilities.", (Category.RPG, Category.MOBA)),
    "mage": ("Mage", "Use spells to deal damage or control the field.", (Category.RPG,)),
    "warrior": ("Warrior", "Lead from the front in close combat.", (Category.RPG,)),
    "rogue": ("Rogue", "Use stealth and quick attacks to create openings.", (Category.RPG,)),
    "summoner": ("Summoner", "Control summoned allies to help the team.", (Category.RPG,)),
    "buffer": ("Buffer", "Use abilities that make teammates stronger.", (Category.RPG,)),
    "debuffer": ("Debuffer", "Use abilities that weaken enemies.", (Category.RPG,)),
    "entry_fragger": ("Entry Fragger", "Enter contested areas first and make room for the team.", (Category.TACTICAL,)),
    "sniper": ("Sniper", "Cover long sightlines and take precise shots from a distance.", (Category.TACTICAL,)),
    "scout": ("Scout", "Explore ahead and share what you find with your team.", (Category.TACTICAL,)),
    "defender": ("Defender", "Protect an area or stop the other team from advancing.", (Category.TACTICAL, Category.SPORTS)),
    "attacker": ("Attacker", "Push toward the objective and create scoring chances.", (Category.TACTICAL,)),
    "anchor": ("Anchor", "Hold an important position while teammates move around.", (Category.TACTICAL,)),
    "controller": ("Controller", "Shape where opponents can see or safely move.", (Category.TACTICAL,)),
    "initiator": ("Initiator", "Help start a push by gathering information or making an opening.", (Category.TACTICAL,)),
    "in_game_leader": ("In-Game Leader", "Guide the team's decisions during play.", (Category.TACTICAL,)),
    "top_laner": ("Top Laner", "Hold the top lane and help in fights when needed.", (Category.MOBA,)),
    "jungler": ("Jungler", "Collect resources between lanes and help teammates in fights.", (Category.MOBA,)),
    "mid_laner": ("Mid Laner", "Control the middle lane and help nearby objectives.", (Category.MOBA,)),
    "carry": ("Carry", "Build strength over the session and help win important fights.", (Category.MOBA,)),
    "roamer": ("Roamer", "Move between areas to help teammates where needed.", (Category.MOBA,)),
    "strategist": ("Strategist", "Plan the team's overall approach and priorities.", (Category.STRATEGY,)),
    "commander": ("Commander", "Direct units and coordinate large team actions.", (Category.STRATEGY,)),
    "economist": ("Economist", "Plan production, spending and upgrades.", (Category.STRATEGY,)),
    "tactician": ("Tactician", "Adapt the team's plan during individual encounters.", (Category.STRATEGY,)),
    "resource_manager": ("Resource Manager", "Track supplies and direct them where needed.", (Category.STRATEGY,)),
    "builder": ("Builder", "Put together structures, bases or useful equipment.", (Category.STRATEGY, Category.SURVIVAL, Category.SANDBOX)),
    "gatherer": ("Gatherer", "Collect materials and supplies for the team.", (Category.SURVIVAL,)),
    "crafter": ("Crafter", "Turn gathered materials into tools and equipment.", (Category.SURVIVAL,)),
    "farmer": ("Farmer", "Grow food or other renewable resources.", (Category.SURVIVAL,)),
    "hunter": ("Hunter", "Track and hunt in-game creatures for supplies.", (Category.SURVIVAL,)),
    "explorer": ("Explorer", "Discover areas, routes and points of interest.", (Category.SURVIVAL, Category.ADVENTURE)),
    "trader": ("Trader", "Manage in-game trades and useful exchanges.", (Category.SURVIVAL,)),
    "driver": ("Driver", "Control the vehicle during the race or route.", (Category.RACING,)),
    "co_driver": ("Co-Driver", "Read route notes and help the driver prepare for turns.", (Category.RACING,)),
    "navigator": ("Navigator", "Plan the route and call out directions.", (Category.RACING,)),
    "race_engineer": ("Race Engineer", "Help plan race strategy and vehicle setup.", (Category.RACING,)),
    "mechanic": ("Mechanic", "Maintain or repair vehicles in the game.", (Category.RACING,)),
    "goalkeeper": ("Goalkeeper", "Guard the goal and stop incoming shots.", (Category.SPORTS,)),
    "midfielder": ("Midfielder", "Connect defense with attack and move the ball forward.", (Category.SPORTS,)),
    "forward": ("Forward", "Create scoring chances and finish attacks.", (Category.SPORTS,)),
    "coach": ("Coach", "Help the team practice and improve its approach.", (Category.SPORTS, Category.FIGHTING)),
    "pilot": ("Pilot", "Fly the aircraft or spacecraft in the simulation.", (Category.SIMULATION,)),
    "engineer": ("Engineer", "Set up and maintain the team's technical systems.", (Category.SIMULATION,)),
    "operator": ("Operator", "Run the equipment needed for the task.", (Category.SIMULATION,)),
    "technician": ("Technician", "Find and fix problems with in-game systems.", (Category.SIMULATION,)),
    "dispatcher": ("Dispatcher", "Coordinate tasks and direct available resources.", (Category.SIMULATION,)),
    "guide": ("Guide", "Help teammates find their way through the game.", (Category.ADVENTURE,)),
    "puzzle_solver": ("Puzzle Solver", "Work through clues and solve challenges with the team.", (Category.ADVENTURE, Category.PARTY)),
    "collector": ("Collector", "Find sets, collectibles and optional items.", (Category.ADVENTURE,)),
    "architect": ("Architect", "Plan the layout and structure of large builds.", (Category.SANDBOX,)),
    "designer": ("Designer", "Plan how an in-game creation will look or work.", (Category.SANDBOX,)),
    "creator": ("Creator", "Turn the team's ideas into in-game creations.", (Category.SANDBOX,)),
    "programmer": ("Programmer", "Use in-game logic or scripting tools to build behavior.", (Category.SANDBOX,)),
    "coordinator": ("Coordinator", "Organize tasks and help teammates work together.", (Category.PARTY, Category.LEADERSHIP)),
    "team_leader": ("Team Leader", "Keep the group focused on a shared goal.", (Category.LEADERSHIP,)),
    "captain": ("Captain", "Represent the team and guide its shared decisions.", (Category.LEADERSHIP,)),
    "shot_caller": ("Shot Caller", "Call the next action when the team must decide quickly.", (Category.LEADERSHIP,)),
    "competitor": ("Competitor", "Take part in matches and practice playing under pressure.", (Category.FIGHTING,)),
    "practice_partner": ("Practice Partner", "Practice specific moves or matchups with a teammate.", (Category.FIGHTING,)),
}
ROLE_CHOICES = [(key, definition[0]) for key, definition in ROLES.items()]


class GameMode(models.TextChoices):
    CO_OP = "co_op", "Co-op"
    MULTIPLAYER = "multiplayer", "Multiplayer"
    MMO = "mmo", "Massively Multiplayer"
    BATTLE_ROYALE = "battle_royale", "Battle Royale"
    CUSTOM = "custom", "Custom Session"


class Playstyle(models.TextChoices):
    CASUAL = "casual", "Casual"
    COMPETITIVE = "competitive", "Competitive"
    STRATEGIC = "strategic", "Strategic"
    CREATIVE = "creative", "Creative"
    EXPLORATION = "exploration", "Exploration"
    COOPERATIVE = "cooperative", "Cooperative"
    COMPLETIONIST = "completionist", "Completionist"
    RELAXED = "relaxed", "Relaxed"
    EXPERIMENTAL = "experimental", "Experimental"
    LEARNING = "learning", "Learning"


class TeamObjective(models.TextChoices):
    RANKED_PRACTICE = "ranked_practice", "Ranked Practice"
    TRAINING = "training", "Training"
    CAMPAIGN_PROGRESSION = "campaign_progression", "Campaign Progression"
    EXPLORATION = "exploration", "Exploration"
    ACHIEVEMENT_HUNTING = "achievement_hunting", "Achievement Hunting"
    RESOURCE_GATHERING = "resource_gathering", "Resource Gathering"
    CREATIVE_BUILDING = "creative_building", "Creative Building"
    PUZZLE_SOLVING = "puzzle_solving", "Puzzle Solving"
    CHALLENGE_COMPLETION = "challenge_completion", "Challenge Completion"
    CASUAL_PLAY = "casual_play", "Casual Play"
