-- mgba_server.lua
-- Multi-client TCP socket server for mGBA
-- Transport only: bytes in, bytes out, taps, frames.
--
-- Protocol (text-based, newline-delimited):
--   Request:  COMMAND[|ARG1|ARG2...]\n
--   Response: OK[|data]\n  or  ERR|message\n
--
-- Commands:
--   TAP|<button>          - Press button for default hold duration
--   TAP|<button>|<frames> - Press button for N frames
--   SCREENSHOT            - Returns PNG bytes: OK|<byte_length>\n<raw PNG bytes>
--   PING                  - Returns OK\n (health check)
--   FRAME                 - OK|<n>: mGBA's own frame count, which runs on through the
--                           fades where the game's vblankCounter2 skips frames
--   PEEK|<hex_addr>|<len>            - Hex dump of a memory range (EWRAM/IWRAM/ROM)
--   READ|<spec>,<spec>...            - Raw bytes for ranges in one frame: OK|<n>\n then n bytes
--                                      spec is <addr>:<len> or @<ptr>:<off>:<len>, hex, EWRAM/IWRAM only
--   POKE|<hex_addr>|<hexbytes>       - Write bytes into EWRAM/IWRAM, for making test states
--   FIND|<hex_start>|<len>|<hexpat>  - Search a range for a byte pattern:
--                                      OK|<count>|<addr>,<addr>... in ascending order
--
-- Nothing here knows what a byte means. Python (addresses.py, game.py) owns every
-- address and every decoder; this script only moves memory and presses buttons.
--
-- Buttons: A, B, START, SELECT, UP, DOWN, LEFT, RIGHT, L, R
--
-- Compatibility: mGBA 0.10+ (Lua 5.4 bitwise operators required)
--
-- Load in mGBA: Tools > Scripting > File > Load script
-- Connect any number of TCP clients to 127.0.0.1:54321

---------------------------------------------------------------------------
-- Configuration
---------------------------------------------------------------------------
local PORT = 54321
local BIND_ADDRESS = nil          -- nil = all interfaces (0.0.0.0)
local DEFAULT_HOLD_FRAMES = 4     -- ~67ms at 60fps, mimics a human tap
-- Use an ABSOLUTE path. emu:screenshot() resolves a relative filename against
-- the loaded ROM's directory, while io.open() resolves against the process cwd;
-- when those differ the write succeeds but the read fails. An absolute path in
-- the OS temp dir keeps both sides pointing at the same file.
local SCREENSHOT_DIR = os.getenv("TEMP") or os.getenv("TMP")
    or os.getenv("TMPDIR") or "."
local SCREENSHOT_PATH = SCREENSHOT_DIR .. "/mgba_server_screenshot.png"
local MAX_RECV_BYTES = 256        -- max bytes per read (commands are short)
local MAX_PEEK_BYTES = 4096       -- max bytes per PEEK (response is hex, so 2x)
local MAX_READ_BYTES = 65536      -- max bytes per READ, raw (one snapshot is under 4 KiB)
local MAX_REQUEST_BYTES = 1024    -- max READ spec line; keeps a snapshot one packet-ish

---------------------------------------------------------------------------
-- Logging
---------------------------------------------------------------------------
local function log(msg)
    console:log("[server] " .. msg)
end

---------------------------------------------------------------------------
-- Button name -> key constant mapping
---------------------------------------------------------------------------
local keyMap
if emu:platform() == C.PLATFORM.GBA then
    keyMap = {
        A      = C.GBA_KEY.A,
        B      = C.GBA_KEY.B,
        START  = C.GBA_KEY.START,
        SELECT = C.GBA_KEY.SELECT,
        UP     = C.GBA_KEY.UP,
        DOWN   = C.GBA_KEY.DOWN,
        LEFT   = C.GBA_KEY.LEFT,
        RIGHT  = C.GBA_KEY.RIGHT,
        L      = C.GBA_KEY.L,
        R      = C.GBA_KEY.R,
    }
else
    keyMap = {
        A      = C.GB_KEY.A,
        B      = C.GB_KEY.B,
        START  = C.GB_KEY.START,
        SELECT = C.GB_KEY.SELECT,
        UP     = C.GB_KEY.UP,
        DOWN   = C.GB_KEY.DOWN,
        LEFT   = C.GB_KEY.LEFT,
        RIGHT  = C.GB_KEY.RIGHT,
    }
end

-- GBA memory regions, used to bound PEEK/FIND and to sanity-check pointers
local EWRAM_START = 0x02000000
local EWRAM_SIZE  = 0x40000    -- 256 KB
local IWRAM_START = 0x03000000
local IWRAM_SIZE  = 0x08000    -- 32 KB
local ROM_START   = 0x08000000
local ROM_END     = 0x09FFFFFF

---------------------------------------------------------------------------
-- State
---------------------------------------------------------------------------
local server = nil             -- the listening socket
local clients = {}             -- table of connected client sockets
local recvBuffers = {}         -- partial receive buffers per client

-- Active button holds: list of { key=<int>, framesLeft=<int> }
local activeHolds = {}

---------------------------------------------------------------------------
-- Helpers
---------------------------------------------------------------------------
local function sendToClient(client, msg)
    local ok, err = client:send(msg)
    if not ok then
        log("Send error: " .. tostring(err))
    end
end

local function removeClient(client)
    for i, c in ipairs(clients) do
        if c == client then
            table.remove(clients, i)
            recvBuffers[client] = nil
            -- Lua's GC seldom collects it, and hasdata's select() fails for fd 1024 and up.
            client:close()
            log("Client disconnected (total: " .. (#clients) .. ")")
            return
        end
    end
end

local function splitString(str, sep)
    local parts = {}
    for part in str:gmatch("([^" .. sep .. "]+)") do
        parts[#parts + 1] = part
    end
    return parts
end

---------------------------------------------------------------------------
-- Command handlers: input and timing
---------------------------------------------------------------------------
local function handleTap(args)
    local buttonName = args[2]
    if not buttonName then
        return "ERR|Missing button name\n"
    end

    buttonName = buttonName:upper()
    local keyConst = keyMap[buttonName]
    if not keyConst then
        return "ERR|Unknown button: " .. buttonName .. "\n"
    end

    local holdFrames = DEFAULT_HOLD_FRAMES
    if args[3] then
        holdFrames = tonumber(args[3])
        if not holdFrames or holdFrames < 1 then
            return "ERR|Invalid frame count\n"
        end
    end

    -- Queue the hold
    activeHolds[#activeHolds + 1] = { key = keyConst, framesLeft = holdFrames }
    emu:addKey(keyConst)

    return "OK\n"
end

local function handleScreenshot(client)
    -- Save screenshot to temp file
    local ok = emu:screenshot(SCREENSHOT_PATH)

    -- Read the PNG file back
    local f = io.open(SCREENSHOT_PATH, "rb")
    if not f then
        return "ERR|Failed to capture screenshot (emu:screenshot returned "
            .. tostring(ok) .. ", path " .. SCREENSHOT_PATH .. ")\n"
    end
    local data = f:read("*a")
    f:close()

    -- Send header then raw bytes
    sendToClient(client, "OK|" .. #data .. "\n")
    sendToClient(client, data)
    return nil  -- already sent
end

local function handlePing()
    return "OK\n"
end

---------------------------------------------------------------------------
-- Memory inspection helpers
---------------------------------------------------------------------------

--- Parse a hex address, with or without an "0x" prefix.
local function parseAddr(s)
    if not s then return nil end
    s = s:gsub("^0[xX]", "")
    return tonumber(s, 16)
end

--- Bytes -> uppercase hex string
local function toHexString(bytes)
    return (bytes:gsub(".", function(c) return string.format("%02X", c:byte()) end))
end

--- "AABBCC" -> the raw 3-byte string. Returns nil on malformed input.
local function parseHexBytes(s)
    s = s:gsub("%s", "")
    if #s == 0 or #s % 2 ~= 0 or s:find("[^0-9a-fA-F]") then return nil end
    return (s:gsub("%x%x", function(pair)
        return string.char(tonumber(pair, 16))
    end))
end

--- True if [addr, addr+len) sits inside a region we can safely read.
local function isReadable(addr, len)
    if not addr or not len or len <= 0 then return false end
    local last = addr + len - 1
    if addr >= EWRAM_START and last < EWRAM_START + EWRAM_SIZE then return true end
    if addr >= IWRAM_START and last < IWRAM_START + IWRAM_SIZE then return true end
    if addr >= ROM_START   and last <= ROM_END                 then return true end
    return false
end

--- True if [addr, addr+len) sits in EWRAM or IWRAM. READ never sends ROM.
local function isRamRange(addr, len)
    if not addr or not len or len <= 0 then return false end
    local last = addr + len - 1
    if addr >= EWRAM_START and last < EWRAM_START + EWRAM_SIZE then return true end
    if addr >= IWRAM_START and last < IWRAM_START + IWRAM_SIZE then return true end
    return false
end

--- Search a memory range for a literal byte pattern.
--- Reads in overlapping chunks so a match straddling a chunk boundary is
--- still found; matches come back in ascending order, so comparing against
--- the previous hit is enough to drop the duplicates that overlap creates.
local function searchMemory(startAddr, length, pattern, maxResults)
    local results = {}
    local patLen  = #pattern
    if patLen == 0 then return results end

    local CHUNK  = 8192
    local offset = 0
    while offset < length do
        local readLen = math.min(CHUNK + patLen - 1, length - offset)
        if readLen < patLen then break end
        local chunk = emu:readRange(startAddr + offset, readLen)
        local idx = 1
        while true do
            local found = chunk:find(pattern, idx, true)
            if not found then break end
            local addr = startAddr + offset + found - 1
            if results[#results] ~= addr then
                results[#results + 1] = addr
                if #results >= maxResults then return results end
            end
            idx = found + 1
        end
        offset = offset + CHUNK
    end
    return results
end

--- One spec: <addr>:<len>, or @<ptr>:<off>:<len> (u32 at ptr, then value + off).
--- Returns the bytes, or nil and a reason.
local function readSpec(spec)
    spec = spec:gsub("^%s+", ""):gsub("%s+$", "")
    if spec:sub(1, 1) == "@" then
        local ptr, off, len = spec:sub(2):match("^([^:]+):([^:]+):([^:]+)$")
        if not ptr then return nil, "Bad spec: " .. spec end
        local ptrAddr, offset, length = parseAddr(ptr), parseAddr(off), parseAddr(len)
        if not ptrAddr or not offset or not length then return nil, "Bad spec: " .. spec end
        if not isRamRange(ptrAddr, 4) then return nil, "Pointer not in EWRAM/IWRAM" end
        local base = emu:read32(ptrAddr)
        if base == 0 then return nil, "Null pointer in " .. spec end
        local target = base + offset
        if not isRamRange(target, length) then return nil, "Range not in EWRAM/IWRAM" end
        return emu:readRange(target, length)
    end
    local addr, len = spec:match("^([^:]+):([^:]+)$")
    if not addr then return nil, "Bad spec: " .. spec end
    local start, length = parseAddr(addr), parseAddr(len)
    if not start or not length then return nil, "Bad spec: " .. spec end
    if not isRamRange(start, length) then return nil, "Range not in EWRAM/IWRAM" end
    return emu:readRange(start, length)
end

--- The READ blob for a spec line, or nil and a reason. Runs inside the caller's frame.
local function buildRead(specLine)
    if not specLine or #specLine == 0 then return nil, "Missing specs" end
    if #specLine > MAX_REQUEST_BYTES then
        return nil, "Request exceeds max of " .. MAX_REQUEST_BYTES .. " bytes"
    end
    if specLine:find("^,") or specLine:find(",$") or specLine:find(",,", 1, true) then
        return nil, "Empty spec"
    end
    local chunks, total = {}, 0
    for spec in specLine:gmatch("[^,]+") do
        local data, err = readSpec(spec)
        if not data then return nil, err end
        total = total + #data
        if total > MAX_READ_BYTES then
            return nil, "Read exceeds max of " .. MAX_READ_BYTES .. " bytes"
        end
        chunks[#chunks + 1] = data
    end
    return table.concat(chunks)
end

--- PEEK|<hex_addr>|<len> -> OK|<uppercase hex>
local function handlePeek(args)
    local addr = parseAddr(args[2])
    local len  = tonumber(args[3]) or 16
    if not addr then return "ERR|Bad address (expected hex)\n" end
    if len < 1 then return "ERR|Length must be >= 1\n" end
    if len > MAX_PEEK_BYTES then
        return "ERR|Length exceeds max of " .. MAX_PEEK_BYTES .. "\n"
    end
    if not isReadable(addr, len) then
        return "ERR|Range not in EWRAM/IWRAM/ROM\n"
    end
    return "OK|" .. toHexString(emu:readRange(addr, len)) .. "\n"
end

--- READ|<spec>,... -> OK|<n>\n then n raw bytes. One processCommand gives one frame cut.
local function handleRead(client, args)
    local blob, err = buildRead(args[2])
    if not blob then return "ERR|" .. err .. "\n" end
    sendToClient(client, "OK|" .. #blob .. "\n")
    sendToClient(client, blob)
    return nil
end

--- POKE|<hex_addr>|<hexbytes> -> OK. RAM only: tests use it to make a state the game can't reach (a trainer unbeaten).
local function handlePoke(args)
    local addr = parseAddr(args[2])
    local bytes = parseHexBytes(args[3] or "")
    if not addr or not bytes then return "ERR|Expected POKE|<hex_addr>|<hexbytes>\n" end
    local last = addr + #bytes - 1
    if not ((addr >= EWRAM_START and last < EWRAM_START + EWRAM_SIZE)
            or (addr >= IWRAM_START and last < IWRAM_START + IWRAM_SIZE)) then
        return "ERR|Range not in EWRAM/IWRAM\n"
    end
    for i = 1, #bytes do emu:write8(addr + i - 1, bytes:byte(i)) end
    return "OK\n"
end

--- FIND|<hex_start>|<len>|<hex_pattern> -> OK|<count>|<addr>,<addr>...
local function handleFind(args)
    local startAddr = parseAddr(args[2])
    local length    = tonumber(args[3])
    local pattern   = args[4] and parseHexBytes(args[4]) or nil

    if not startAddr then return "ERR|Bad start address (expected hex)\n" end
    if not length or length < 1 then return "ERR|Bad length\n" end
    if not pattern then return "ERR|Bad hex pattern\n" end
    if not isReadable(startAddr, length) then
        return "ERR|Range not in EWRAM/IWRAM/ROM\n"
    end

    local hits = searchMemory(startAddr, length, pattern, 64)
    local out = {}
    for i, addr in ipairs(hits) do out[i] = string.format("%08X", addr) end
    return "OK|" .. #out .. "|" .. table.concat(out, ",") .. "\n"
end

local function processCommand(client, line)
    local args = splitString(line, "|")
    local cmd = args[1]:upper()

    if cmd == "TAP" then
        return handleTap(args)
    elseif cmd == "SCREENSHOT" then
        return handleScreenshot(client)
    elseif cmd == "PEEK" then
        return handlePeek(args)
    elseif cmd == "READ" then
        return handleRead(client, args)
    elseif cmd == "POKE" then
        return handlePoke(args)
    elseif cmd == "FIND" then
        return handleFind(args)
    elseif cmd == "PING" then
        return handlePing()
    elseif cmd == "FRAME" then
        return "OK|" .. emu:currentFrame() .. "\n"
    else
        return "ERR|Unknown command: " .. cmd .. "\n"
    end
end

---------------------------------------------------------------------------
-- Per-frame: process button holds
---------------------------------------------------------------------------
local function tickHolds()
    local i = 1
    while i <= #activeHolds do
        local hold = activeHolds[i]
        hold.framesLeft = hold.framesLeft - 1
        if hold.framesLeft <= 0 then
            emu:clearKey(hold.key)
            table.remove(activeHolds, i)
        else
            i = i + 1
        end
    end
end

---------------------------------------------------------------------------
-- Per-frame: accept new connections and read from clients
---------------------------------------------------------------------------
local function tickNetwork()
    if not server then return end

    -- Accept new connections (non-blocking via hasdata)
    if server:hasdata() then
        local newClient, err = server:accept()
        if newClient then
            clients[#clients + 1] = newClient
            recvBuffers[newClient] = ""
            log("Client connected (total: " .. #clients .. ")")
        end
    end

    -- Read from each connected client
    local toRemove = {}
    for i, client in ipairs(clients) do
        if client:hasdata() then
            local data, err = client:receive(MAX_RECV_BYTES)
            if data then
                recvBuffers[client] = (recvBuffers[client] or "") .. data

                -- Process complete lines (newline-delimited)
                while true do
                    local buf = recvBuffers[client]
                    local nlPos = buf:find("\n")
                    if not nlPos then break end

                    local line = buf:sub(1, nlPos - 1):gsub("\r", "")
                    recvBuffers[client] = buf:sub(nlPos + 1)

                    if #line > 0 then
                        local response = processCommand(client, line)
                        if response then
                            sendToClient(client, response)
                        end
                    end
                end
            else
                -- nil data = disconnected or error
                toRemove[#toRemove + 1] = client
            end
        end
    end

    for _, client in ipairs(toRemove) do
        removeClient(client)
    end
end

---------------------------------------------------------------------------
-- Start the server
---------------------------------------------------------------------------
local function startServer()
    server = socket.bind(BIND_ADDRESS, PORT)
    if not server then
        log("ERROR: Failed to bind to port " .. PORT)
        return
    end

    local listenResult, err = server:listen()
    if listenResult == nil then
        log("ERROR: Failed to listen: " .. tostring(err))
        server = nil
        return
    end

    log("Listening on port " .. PORT)
    log("Commands: TAP|<button>[|<frames>], SCREENSHOT, PING, FRAME")
    log("Memory:   PEEK, READ, POKE, FIND")
    log("Buttons: A, B, START, SELECT, UP, DOWN, LEFT, RIGHT" ..
        (keyMap.L and ", L, R" or ""))
end

---------------------------------------------------------------------------
-- Frame callback — the main loop
---------------------------------------------------------------------------
callbacks:add("frame", function()
    tickNetwork()
    tickHolds()
end)

-- Go
startServer()
