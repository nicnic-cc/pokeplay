-- Keep the game's text speed on Fast. Text prints letter by letter, and the harness takes its screenshot
-- after a fixed wait (--delay), so slower text reaches the model cut off mid-sentence.
-- Text speed is the low 3 bits at SaveBlock2+0x14 (0 slow, 1 mid, 2 fast); the pointer is upstream's PTR_SAVEBLOCK2.

local PTR_SAVEBLOCK2 = 0x0300500C
local OPTIONS = 0x14
local FAST = 2

callbacks:add("frame", function()
    local sb2 = emu:read32(PTR_SAVEBLOCK2)
    -- Before a game is loaded the pointer is not set; only write inside EWRAM.
    if sb2 < 0x02000000 or sb2 >= 0x02040000 then return end
    local options = emu:read16(sb2 + OPTIONS)
    if options & 7 ~= FAST then
        emu:write16(sb2 + OPTIONS, (options & ~7) | FAST)
    end
end)

console:log("[textspeed] keeping text speed on Fast")
