import argparse
import asyncio

from homedeck.devices import MODELS
from homedeck.homedeck import HomeDeck

parser = argparse.ArgumentParser(description='HomeDeck')
parser.add_argument('--model', choices=MODELS, help='Deck model (default: $DECK_MODEL or d200)')
args = parser.parse_args()


async def main():
    deck = HomeDeck(model=args.model)
    await deck.connect()

asyncio.run(main())
