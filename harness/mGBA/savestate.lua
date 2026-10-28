-- Save states over TCP, next to upstream's mgba_server.lua (its own port, so upstream stays untouched).
-- Commands, one per line: SAVE <name>, LOAD <name>. Reply: OK or ERR|<why>.
-- Files go to $STATES (default /data/states) as <name>.ss0.

local PORT = 54322
local DIR = os.getenv("STATES") or "/data/states"
os.execute("mkdir -p '" .. DIR .. "'")

local server = socket.bind(nil, PORT)
local clients, buffers = {}, {}

local function pathFor(name)
    -- Names come from the network; keep them to one plain path segment.
    if not name or not name:match("^[%w_%-]+$") then return nil end
    return DIR .. "/" .. name .. ".ss0"
end

local function handle(line)
    local cmd, name = line:match("^(%u+)%s+(.+)$")
    local path = pathFor(name)
    if not path then return "ERR|usage: SAVE <name> or LOAD <name>, name of letters, digits, _ or -" end
    if cmd == "SAVE" then
        return emu:saveStateFile(path) and "OK" or "ERR|could not write " .. path
    elseif cmd == "LOAD" then
        return emu:loadStateFile(path) and "OK" or "ERR|could not load " .. path
    end
    return "ERR|unknown command " .. tostring(cmd)
end

local function tick()
    if server:hasdata() then
        local c = server:accept()
        if c then clients[#clients + 1] = c; buffers[c] = "" end
    end
    for i = #clients, 1, -1 do
        local c = clients[i]
        if c:hasdata() then
            local data = c:receive(256)
            if data then
                buffers[c] = buffers[c] .. data
                for line in buffers[c]:gmatch("([^\n]*)\n") do
                    c:send(handle(line:gsub("\r", "")) .. "\n")
                end
                buffers[c] = buffers[c]:match("[^\n]*$")
            else
                -- Unclosed, it outlives the client and pushes new fds past select()'s 1024.
                table.remove(clients, i); buffers[c] = nil; c:close()
            end
        end
    end
end

if server and server:listen() then
    callbacks:add("frame", tick)
    console:log("[savestate] listening on port " .. PORT .. ", states in " .. DIR)
else
    console:log("[savestate] ERROR: could not listen on port " .. PORT)
end
