"""The one door to KeepCool's commands: python kc.py <command> [...], from any folder and without installing.

The skills call this file with the path of the plugin in front. "python kc.py" alone lists the commands.
"""

import importlib
import sys

COMMANDS = {
    "setup": "prepare a project and this machine, see what the rounds weigh, clean them",
    "guide": "take the rules out of a style guide the project already has, once",
    "round": "make a round of things to judge",
    "trust": "list the commands of a project, or open the page where they are approved",
    "review": "open the page of a round, collect what was answered",
    "check": "run the checks of the rules on a round, or say which rules hold for it",
    "proposal": "open the page where a proposed rule is decided, collect what was answered",
    "approve": "keep what was approved, carry it into the product",
    "export": "one sheet picture and one JSON for each family of approved animations, and the approved sounds as files and one JSON",
    "models": "the models a project needs: what is there, downloading them, which are not needed any more",
    "learn": "what the answers say: hypotheses, rules to propose, whether a rule helps",
    "recipe": "check a recipe, plan what it would draw, list recipes, styles and workflows",
    "comfy": "start and stop ComfyUI, free its memory, wait while the graphics card is busy",
    "remote": "ComfyUI on another machine: set it up, start it through ssh and a tunnel, its models",
    "servers": "several ComfyUI servers in an order of priority: list, add, remove, move, status, start, stop",
    "generate": "plan what to draw with ComfyUI, draw it after a yes, draw again what did not pass",
    "fix": "correct one picture outside a round: mark what is wrong, then retouch it, or correct what made it",
    "pixel": "pixel art: make large pictures small, compare the methods, set up what it needs",
    "audio": "sounds: measures of audio files and listening copies at one loudness, set up what it needs",
    "methods": "open the page that compares the methods of reduction to pixel art, collect the one that was chosen",
}

MODULES = {"round": "rounds", "approve": "approvals", "check": "checks", "learn": "learning", "proposal": "proposals", "recipe": "recipes", "comfy": "server"}


def main(arguments: "list[str]") -> int:
    if not arguments or arguments[0] not in COMMANDS:
        print("usage: python kc.py <command> [...]\n", file=sys.stderr)
        for name, words in COMMANDS.items():
            print(f"  {name:8} {words}", file=sys.stderr)
        return 2
    name = arguments[0]
    try:
        module = importlib.import_module(f"keepcool.{MODULES.get(name, name)}")
    except ModuleNotFoundError as error:
        if error.name != f"keepcool.{MODULES.get(name, name)}":
            raise
        print(f"keepcool: this version has no {name} command yet.", file=sys.stderr)
        return 2
    return module.main(arguments[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
