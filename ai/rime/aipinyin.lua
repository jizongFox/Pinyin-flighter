-- aipinyin: reorder Rime's leading candidates with a local language model that sees the text
-- typed before (per Rime session, i.e. per window). Asks aipinyin_server over a Unix socket with a
-- hard timeout; on any problem the candidates pass through in Rime's own order.

local M = {}

local client
do
  package.cpath = rime_api.get_user_data_dir() .. "/lua/?.so;" .. package.cpath
  local ok, mod = pcall(require, "aipinyin_client")
  if ok then
    client = mod
  else
    log.error("aipinyin: cannot load aipinyin_client: " .. tostring(mod))
  end
end

local function han_only(s)
  if s == "" then return false end
  for _, cp in utf8.codes(s) do
    if not ((cp >= 0x4E00 and cp <= 0x9FFF) or (cp >= 0x3400 and cp <= 0x4DBF)
            or (cp >= 0x20000 and cp <= 0x323AF)) then
      return false
    end
  end
  return true
end

local function tail(s, n)  -- last n UTF-8 characters
  local len = utf8.len(s)
  if not len then return "" end
  if len <= n then return s end
  return s:sub(utf8.offset(s, len - n + 1))
end

function M.init(env)
  local cfg = env.engine.schema.config
  env.k = cfg:get_int("aipinyin/candidates") or 10
  env.ctx_chars = cfg:get_int("aipinyin/context_chars") or 32
  env.timeout = cfg:get_int("aipinyin/timeout_ms") or 80
  env.idle = cfg:get_int("aipinyin/idle_reset_s") or 300
  env.socket = os.getenv("AIPINYIN_SOCKET")
      or ((os.getenv("XDG_RUNTIME_DIR") or "/tmp") .. "/aipinyin.sock")
  env.history, env.last_commit = "", 0
  env.cache, env.cache_n = {}, 0
  env.notifier = env.engine.context.commit_notifier:connect(function(ctx)
    local now = os.time()
    local text = ctx:get_commit_text()
    if now - env.last_commit > env.idle then env.history = "" end
    env.history = tail(env.history .. text, env.ctx_chars)
    env.last_commit = now
    -- Tell the server what was finally committed (and from which keys), for its decision log.
    if client and client.notify then
      pcall(client.notify, env.socket,
            "AIPC\t" .. ctx.input:gsub("[\t\r\n]", " ") .. "\t" .. text:gsub("[\t\r\n]", " ") .. "\n", 20)
    end
  end)
end

function M.fini(env)
  if env.notifier then env.notifier:disconnect() end
end

local function context_text(env)
  -- Tests (and future front-ends) can hand in the context explicitly.
  local given = env.engine.context:get_property("aipinyin_context")
  if given ~= "" then return tail(given, env.ctx_chars) end
  if os.time() - env.last_commit > env.idle then return "" end
  return env.history
end

-- Returns buf reordered, or nil to keep Rime's order.
local function rerank(buf, env)
  local seg = env.engine.context.composition:back()
  -- Only plain pinyin; leave radical lookup, symbols, numbers etc. alone.
  if not seg or not seg:has_tag("abc") then return nil end
  local slots = {}  -- positions of candidates that spell the whole input in Chinese characters
  for i, c in ipairs(buf) do
    if c.start == seg.start and c._end == seg._end and han_only(c.text) then slots[#slots + 1] = i end
  end
  if #slots < 2 then return nil end
  local ctx = context_text(env)
  if ctx == "" then return nil end

  local parts = { (ctx:gsub("[\t\r\n]", " ")) }
  for _, i in ipairs(slots) do
    parts[#parts + 1] = tostring(i - 1)
    parts[#parts + 1] = buf[i].text
  end
  local key = table.concat(parts, "\t")
  local reply = env.cache[key]
  if not reply then
    -- The deadline lets the server skip requests we have already given up on.
    local deadline = client.now_ms() + env.timeout
    reply = client.request(env.socket, "AIP2\t" .. deadline .. "\t" .. key .. "\n", env.timeout)
    if not reply or reply:sub(1, 3) == "ERR" then return nil end
    if env.cache_n >= 256 then env.cache, env.cache_n = {}, 0 end
    env.cache[key], env.cache_n = reply, env.cache_n + 1
  end

  local order, seen = {}, {}
  for n in reply:gmatch("%d+") do
    local j = tonumber(n) + 1
    if j > #slots or seen[j] then return nil end
    seen[j] = true
    order[#order + 1] = j
  end
  if #order ~= #slots then return nil end
  local out = { table.unpack(buf) }
  for k, j in ipairs(order) do out[slots[k]] = buf[slots[j]] end
  return out
end

function M.func(input, env)
  local buf, flushed = {}, false
  local function flush()
    local out
    if client then
      local ok, res = pcall(rerank, buf, env)
      if ok then out = res else log.warning("aipinyin: " .. tostring(res)) end
    end
    for _, c in ipairs(out or buf) do yield(c) end
    flushed = true
  end
  for cand in input:iter() do
    if flushed then
      yield(cand)
    else
      buf[#buf + 1] = cand
      if #buf >= env.k then flush() end
    end
  end
  if not flushed then flush() end
end

return M
