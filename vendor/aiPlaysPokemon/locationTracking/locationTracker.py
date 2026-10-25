import json  # needed to read connection / instance data
import os  # needed for file path operations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "harness"))
import rommaps


class LocationTracker:
    """
    Tracks the player's location in Pokemon Leaf Green from game RAM.

    The map comes from GAME_STATE's map_bank/map_number, looked up in the ROM's
    map list (harness/rommaps.py), and the tile is RAM x, y. Shared interiors
    (Pokemon Center / Mart) resolve their instance via the registry in
    connections.json.
    """

    TILE_SIZE = 16

    def __init__(self, connectionDataDir=None):
        if connectionDataDir is None:
            connectionDataDir = os.path.join(os.path.dirname(__file__), 'connectionData')

        self.instances = {}    # instanceId -> {template, bank, number, ...}
        self._instanceByBankNum = {}  # (bank, number) -> instanceId
        self._loadConnections(connectionDataDir)

        self._mapNameByBankNum = dict(rommaps.need().names)  # the ROM's map list

        self.currentMap = None
        self.currentPosition = None  # (x, y) pixel coords of player on the map
        self.currentTile = None      # (col, row)
        self.currentConfidence = 0.0
        self.currentInstance = None

    def _loadConnections(self, connectionDataDir):
        connPath = os.path.join(connectionDataDir, 'connections.json')
        if not os.path.exists(connPath):
            return
        with open(connPath, 'r') as f:
            data = json.load(f)
        self.instances = data.get('instances', {})
        for instId, rec in self.instances.items():
            if 'bank' in rec and 'number' in rec:
                self._instanceByBankNum[(rec['bank'], rec['number'])] = instId

    def locateFromState(self, gameState):
        """Fix the player from RAM alone: the tile is RAM x, y, with no offset.

        Returns None when the map isn't registered by bank and number.
        """
        mapName = self._mapFromState(gameState)
        if mapName is None:
            return None
        player = gameState.get('player', gameState)
        x, y = player.get('x'), player.get('y')
        if x is None or y is None:
            return None
        return self._buildFix(mapName, (x, y), 1.0, gameState, source='ram')

    def _buildFix(self, mapName, tile, confidence, gameState, source):
        """Assemble a fix (and update cached state) from an already-known tile."""
        instance = self.disambiguateInstance(mapName, gameState)
        position = (tile[0] * self.TILE_SIZE, tile[1] * self.TILE_SIZE)

        self.currentMap = mapName
        self.currentPosition = position
        self.currentTile = tile
        self.currentConfidence = confidence
        self.currentInstance = instance

        print(f'LocationTracker: {mapName} tile {tile} '
              f'(from {source}{", " + instance if instance else ""})')

        return {
            'mapName': mapName,
            'position': position,
            'tile': tile,
            'confidence': confidence,
            'instance': instance,
            'source': source,
        }

    @staticmethod
    def _bankNumFromState(gameState):
        """Extract (bank, number) from a GAME_STATE dict, or None."""
        if not gameState:
            return None
        player = gameState.get('player', gameState)
        bank = player.get('map_bank')
        number = player.get('map_number')
        if bank is None or number is None:
            return None
        return (bank, number)

    def _mapFromState(self, gameState):
        """Resolve the authoritative mapName from game RAM, or None.

        Returns None when there's no game state, no bank/number, or the pair
        isn't one of the ROM's maps.
        """
        bankNum = self._bankNumFromState(gameState)
        if bankNum is None:
            return None
        return self._mapNameByBankNum.get(bankNum)

    def disambiguateInstance(self, mapName, gameState):
        """
        Resolve the world instance for a (possibly shared) map.

        Uses GAME_STATE's map_bank/map_number against the instance registry.
        Returns an instanceId, or None when not a shared map / not resolvable.
        """
        bankNum = self._bankNumFromState(gameState)
        if bankNum is None:
            return None
        return self._instanceByBankNum.get(bankNum)
