-- aipinyin: let a local language model that sees the text typed before (per Rime session, i.e. per
-- window) reorder Rime's leading candidates, and offer typo corrections:
--   * rerank: the candidates that spell the whole input in Chinese characters are reordered.
--   * correct: one-edit variants of the input (missing / extra / neighbouring-key / swapped letter)
--     that split into standard pinyin syllables are looked up with Rime's own translator; the best
--     few compete with the real candidates, paying a penalty. The winner is shown only if the model
--     ranks it high enough, marked with the corrected pinyin.
--   * generate (optional): the server also writes text for the input itself, in the time left before
--     the deadline; the best few are sorted together with Rime's candidates by the same score,
--     marked 〔AI〕.
-- Talks to aipinyin_server over a Unix socket with a hard timeout; on any problem the candidates pass
-- through in Rime's own order.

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

local SYLLABLES = {}
for s in table.concat({
  "a ai an ang ao ba bai ban bang bao bei ben beng bi bian biang biao bie bin bing bo bong bu ca ",
  "cai can cang cao ce cei cen ceng cha chai chan chang chao che chen cheng chi chong chou chu ",
  "chua chuai chuan chuang chui chun chuo ci cong cou cu cuan cui cun cuo da dai dan dang dao de ",
  "dei den deng di dia dian diao die din ding diu dong dou du duan dui dun duo e ei en eng er fa ",
  "fan fang fei fen feng fiao fo fou fu ga gai gan gang gao ge gei gen geng gong gou gu gua guai ",
  "guan guang gui gun guo ha hai han hang hao he hei hen heng hong hou hu hua huai huan huang hui ",
  "hun huo ji jia jian jiang jiao jie jin jing jiong jiu ju juan jue jun ka kai kan kang kao ke ",
  "kei ken keng kong kou ku kua kuai kuan kuang kui kun kuo la lai lan lang lao le lei len leng li ",
  "lia lian liang liao lie lin ling liu lo long lou lu luan lun luo lv lve ma mai man mang mao me ",
  "mei men meng mi mian miao mie min ming miu mo mou mu na nai nan nang nao ne nei nen neng ni nia ",
  "nian niang niao nie nin ning niu nong nou nu nuan nun nuo nv nve o ou pa pai pan pang pao pei ",
  "pen peng pi pian piao pie pin ping po pou pu qi qia qian qiang qiao qie qin qing qiong qiu qu ",
  "quan que qun ran rang rao re ren reng ri rong rou ru rua ruan rui run ruo sa sai san sang sao ",
  "se sen seng sha shai shan shang shao she shei shen sheng shi shou shu shua shuai shuan shuang ",
  "shui shun shuo si song sou su suan sui sun suo ta tai tan tang tao te tei teng ti tian tiao tie ",
  "ting tong tou tu tuan tui tun tuo wa wai wan wang wei wen weng wo wong wu xi xia xian xiang ",
  "xiao xie xin xing xiong xiu xu xuan xue xun ya yan yang yao ye yi yin ying yo yong you yu yuan ",
  "yue yun za zai zan zang zao ze zei zen zeng zha zhai zhan zhang zhao zhe zhei zhen zheng zhi ",
  "zhong zhou zhu zhua zhuai zhuan zhuang zhui zhun zhuo zi zong zou zu zuan zui zun zuo ",
}):gmatch("%a+") do
  SYLLABLES[s] = true
end

local NEIGHBOURS = {}  -- QWERTY keys around each key
do
  local rows = { "qwertyuiop", "asdfghjkl", "zxcvbnm" }
  for r, row in ipairs(rows) do
    for i = 1, #row do
      local nb = {}
      local function add(rr, j)
        local x = rows[rr] and rows[rr]:sub(j, j) or ""
        if x ~= "" then nb[#nb + 1] = x end
      end
      add(r, i - 1); add(r, i + 1)
      add(r - 1, i); add(r - 1, i + 1)
      add(r + 1, i - 1); add(r + 1, i)
      NEIGHBOURS[row:sub(i, i)] = nb
    end
  end
end

local LETTERS = "abcdefghijklmnopqrstuvwxyz"

local function splits(s)  -- can s be cut into standard syllables?
  local ok = { [0] = true }
  for i = 1, #s do
    ok[i] = false
    for j = math.max(0, i - 6), i - 1 do
      if ok[j] and SYLLABLES[s:sub(j + 1, i)] then
        ok[i] = true
        break
      end
    end
  end
  return ok[#s]
end

-- One-edit variants of s that split into standard syllables. fuzzy[v] is true when the edit only
-- adds or drops the h of zh/ch/sh or the g of -ng (sound confusions rather than slips).
local function variants(s)
  local out, seen, fuzzy = {}, { [s] = true }, {}
  local function try(v, is_fuzzy)
    if not seen[v] and #v >= 2 then
      seen[v] = true
      if splits(v) then
        out[#out + 1] = v
        fuzzy[v] = is_fuzzy or nil
      end
    end
  end
  local n = #s
  for i = 1, n do  -- an extra letter
    local c, prev = s:sub(i, i), s:sub(i - 1, i - 1)
    try(s:sub(1, i - 1) .. s:sub(i + 1), (c == "h" and prev:match("^[zcs]$") ~= nil) or (c == "g" and prev == "n"))
  end
  for i = 1, n - 1 do try(s:sub(1, i - 1) .. s:sub(i + 1, i + 1) .. s:sub(i, i) .. s:sub(i + 2)) end  -- swapped
  for i = 1, n do  -- a neighbouring key
    for _, c in ipairs(NEIGHBOURS[s:sub(i, i)] or {}) do try(s:sub(1, i - 1) .. c .. s:sub(i + 1)) end
  end
  for i = 0, n do  -- a missing letter
    local prev = s:sub(i, i)
    for k = 1, #LETTERS do
      local c = LETTERS:sub(k, k)
      try(s:sub(1, i) .. c .. s:sub(i + 1), (c == "h" and prev:match("^[zcs]$") ~= nil) or (c == "g" and prev == "n"))
    end
  end
  return out, fuzzy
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

local function clean(s)
  return (s:gsub("[\t\r\n]", " "))
end

local function selected_fields(ctx, text)
  local seg = ctx.composition:back()
  local cand = ctx:get_selected_candidate()
  if not cand or not seg or cand.text ~= text or cand.start ~= 0 or cand._end ~= #ctx.input then
    return nil  -- raw text, combined segments, or unavailable selection
  end
  local source
  if seg:has_tag("prediction") then
    source = "prediction"
  elseif cand.type == "aipinyin_completion" then
    source = "completion"
  elseif cand.type == "aipinyin" then
    if cand.comment == "〔AI〕" then
      source = "generated"
    elseif cand.comment:match("^〔[a-z]+〕$") then
      source = "correction"
    end
  elseif seg:has_tag("abc") and han_only(text) then
    source = "rime"
  end
  return source, seg.selected_index
end

-- s cut into exactly n standard syllables, each followed by a space; nil unless there is one way only.
local function only_split(s, n)
  local found, count = nil, 0
  local function walk(from, left, code)
    local rest = #s - from + 1
    if count > 1 or rest < left or rest > 6 * left then return end
    if left == 0 then
      found, count = code, count + 1
      return
    end
    for len = 1, math.min(6, rest) do
      local syllable = s:sub(from, from + len - 1)
      if SYLLABLES[syllable] then walk(from + len, left - 1, code .. syllable .. " ") end
    end
  end
  walk(1, n, "")
  return count == 1 and found or nil
end

-- Rime learns the words it offers itself. Teach it a picked generated one too, or that word would have
-- to be picked as 〔AI〕 every time. The session stays open, as after Rime's own commits: a BackSpace
-- within 3 seconds makes Rime forget it.
local function learn(ctx, text, mem)
  if selected_fields(ctx, text) ~= "generated" or not ctx.input:match("^[a-z]+$") then return end
  local code = only_split(ctx.input, utf8.len(text))
  if not code then return end
  local entry = DictEntry()
  entry.text, entry.custom_code = text, code
  if mem.start_session then mem:start_session() end
  mem:update_userdict(entry, 1, "")
end

local function init_trace(env, cfg)
  env.log_selected = cfg:get_bool("aipinyin/log_selected_candidate") == true
  if not env.log_selected then return end
  local file = io.open("/proc/sys/kernel/random/uuid", "r")
  if file then
    env.trace_id = file:read("*l")
    file:close()
  end
  env.trace_seq = 0
end

local function traced_request(env, request)
  if not env.trace_id then return request end
  env.trace_seq = env.trace_seq + 1
  local trace = env.trace_id .. ":" .. env.trace_seq
  return "AIPT\t" .. trace .. "\t" .. request, trace
end

function M.init(env)
  local cfg = env.engine.schema.config
  env.k = cfg:get_int("aipinyin/candidates") or 10
  env.ctx_chars = cfg:get_int("aipinyin/context_chars") or 32
  env.timeout = cfg:get_int("aipinyin/timeout_ms") or 80
  env.idle = cfg:get_int("aipinyin/idle_reset_s") or 300
  env.cor_min = cfg:get_int("aipinyin/correction_min_len") or 4
  env.swap_initials = cfg:get_bool("aipinyin/swap_initials") == true
  env.cor_max = cfg:get_int("aipinyin/max_corrections") or 8
  env.cor_budget = cfg:get_int("aipinyin/correction_budget_ms") or 15
  env.cor_show = cfg:get_int("aipinyin/correction_show") or 2
  env.cor_first_margin = tonumber(cfg:get_string("aipinyin/correction_first_margin") or "") or 4
  env.cor_min_margin = tonumber(cfg:get_string("aipinyin/correction_min_margin") or "")
  env.cor_penalty = tostring(tonumber(cfg:get_string("aipinyin/correction_penalty") or "") or 6)
  env.cor_penalty_fuzzy = tostring(tonumber(cfg:get_string("aipinyin/correction_penalty_fuzzy") or "")
                                   or tonumber(env.cor_penalty))
  env.gen = cfg:get_bool("aipinyin/generate") == true
  env.gen_min = cfg:get_int("aipinyin/generate_min_len") or 4
  env.gen_penalty = tostring(tonumber(cfg:get_string("aipinyin/generate_penalty") or "") or 2)
  env.gen_max = tostring(cfg:get_int("aipinyin/generate_max") or 2)
  env.predict_limit = cfg:get_int("aipinyin/predict_max_candidates") or 7
  env.complete = cfg:get_bool("aipinyin/predict_complete") == true
  init_trace(env, cfg)
  if cfg:get_bool("aipinyin/correction") ~= false and client then
    local ok, tran = pcall(Component.Translator, env.engine, "", "script_translator@translator")
    if ok and tran then
      env.tran = tran
    else
      log.warning("aipinyin: typo correction off, cannot create a translator: " .. tostring(tran))
    end
  end
  if env.gen then
    local ok, mem = pcall(Memory, env.engine, env.engine.schema)
    if ok then env.mem = mem else log.warning("aipinyin: cannot learn generated words: " .. tostring(mem)) end
  end
  env.socket = os.getenv("AIPINYIN_SOCKET")
      or ((os.getenv("XDG_RUNTIME_DIR") or "/tmp") .. "/aipinyin.sock")
  env.history, env.last_commit = "", 0
  env.cache, env.cache_n = {}, 0
  env.notifier = env.engine.context.commit_notifier:connect(function(ctx)
    local now = os.time()
    local text = ctx:get_commit_text()
    if env.mem then
      local ok, err = pcall(learn, ctx, text, env.mem)
      if not ok then log.warning("aipinyin learn: " .. tostring(err)) end
    end
    if now - env.last_commit > env.idle then env.history = "" end
    env.history = tail(env.history .. text, env.ctx_chars)
    env.last_commit = now
    -- Tell the server what was finally committed (and from which keys), for its decision log.
    if client and client.notify then
      local fields = ""
      if env.log_selected or env.complete then
        local ok, source, index = pcall(selected_fields, ctx, text)
        source = ok and source or nil
        local trace
        if source == "prediction" then
          trace = ctx:get_property("aipinyin_prediction_trace")
        elseif source and env.trace_input == ctx.input then
          trace = env.trace
        end
        if source == "completion" then
          fields = "\tcompletion\t" .. index
        elseif env.log_selected then
          fields = "\t" .. (source or "") .. "\t" .. (source and index or "") .. "\t" .. (trace or "")
        end
        env.trace, env.trace_input = nil, nil
      end
      pcall(client.notify, env.socket, "AIPC\t" .. clean(ctx.input) .. "\t" .. clean(text) .. fields .. "\n", 20)
    end
  end)
end

function M.fini(env)
  if env.notifier then env.notifier:disconnect() end
  if env.mem and env.mem.disconnect then env.mem:disconnect() end
end

local function context_text(env)
  -- Tests (and future front-ends) can hand in the context explicitly.
  local given = env.engine.context:get_property("aipinyin_context")
  if given ~= "" then return tail(given, env.ctx_chars) end
  if os.time() - env.last_commit > env.idle then return "" end
  return env.history
end

-- Rime accepts an abbreviated tail after full pinyin, e.g. nijuede + zmy.
local INITIAL_SUFFIX = ("[bpmfdtnlgkhjqxrzcsyw]"):rep(3) .. "$"

local function swap_variants(input)
  local stem, a, b, c = input:match("^(.*)(.)(.)(.)$")
  local out = {}
  if a ~= b then out[#out + 1] = stem .. b .. a .. c end
  if b ~= c then out[#out + 1] = stem .. a .. c .. b end
  return out
end

local function same_phrase_prefix(a, b)
  local n = utf8.len(a)
  return n > 3 and n == utf8.len(b)
      and a:sub(1, utf8.offset(a, -3) - 1) == b:sub(1, utf8.offset(b, -3) - 1)
end

-- The best few corrections: Rime's first candidate for each variant, by Rime's own quality.
local function corrections(input, buf, env)
  local have, found = {}, {}
  for _, c in ipairs(buf) do have[c.text] = true end
  local t0 = client.now_ms()
  local vs, fuzzy, initials = {}, {}, {}
  if #input >= env.cor_min then vs, fuzzy = variants(input) end
  if env.swap_initials and input:match(INITIAL_SUFFIX) and not splits(input) then
    for _, v in ipairs(swap_variants(input)) do
      if not splits(v) then
        initials[v] = true
        vs[#vs + 1] = v
      end
    end
  end
  for _, v in ipairs(vs) do
    if client.now_ms() - t0 > env.cor_budget then break end
    local seg = Segment(0, #v)
    seg.tags = Set({ "abc" })
    local tr = env.tran:query(v, seg)
    if tr then
      for c in tr:iter() do
        if c._end == #v and han_only(c.text) and not have[c.text] and (not initials[v] or utf8.len(c.text) >= 3) then
          have[c.text] = true
          found[#found + 1] = { text = c.text, variant = v, quality = c.quality, initials = initials[v],
                                penalty = initials[v] and "0" or (fuzzy[v] and env.cor_penalty_fuzzy or env.cor_penalty) }
        end
        break
      end
    end
  end
  table.sort(found, function(a, b) return a.quality > b.quality end)
  return { table.unpack(found, 1, math.min(#found, env.cor_max)) }
end

-- Returns buf reordered (possibly with a correction inserted), or nil to keep Rime's order.
local function rerank(buf, env)
  env.trace, env.trace_input = nil, nil
  local context = env.engine.context
  local seg = context.composition:back()
  -- Only plain pinyin; leave radical lookup, symbols, numbers etc. alone.
  if not seg or not seg:has_tag("abc") then return nil end
  local slots = {}  -- positions of candidates that spell the whole input in Chinese characters
  for i, c in ipairs(buf) do
    if c.start == seg.start and c._end == seg._end and han_only(c.text) then slots[#slots + 1] = i end
  end
  local input = context.input:sub(seg.start + 1, seg._end)
  local cors = {}
  if env.tran and (#input >= env.cor_min or (env.swap_initials and #input == 3 and input:match(INITIAL_SUFFIX)))
      and input:match("^[a-z]+$") then
    cors = corrections(input, buf, env)
  end
  local ctx = context_text(env)
  -- Without context the model only judges corrections and generated text; Rime's own order is kept.
  local rerank_own = ctx ~= "" and #slots >= 2
  local gen = env.gen and #input >= env.gen_min and input:match("^[a-z']+$") ~= nil and #slots + #cors >= 1
  if not rerank_own and #cors == 0 and not gen then return nil end

  local head = gen and "AIP4" or "AIP3"
  local parts = gen and { clean(input), env.gen_penalty, env.gen_max, clean(ctx) } or { clean(input), clean(ctx) }
  for _, i in ipairs(slots) do
    parts[#parts + 1] = tostring(i - 1) .. "\t0\t\t" .. buf[i].text
  end
  for _, c in ipairs(cors) do
    parts[#parts + 1] = "0\t" .. c.penalty .. "\t" .. c.variant .. "\t" .. c.text
  end
  local key = table.concat(parts, "\t")
  local cached = env.cache[key]
  local reply, trace
  if cached then reply, trace = cached.reply, cached.trace end
  if not reply then
    -- The deadline lets the server skip requests we have already given up on.
    local deadline = client.now_ms() + env.timeout
    local request
    request, trace = traced_request(env, head .. "\t" .. deadline .. "\t" .. key .. "\n")
    reply = client.request(env.socket, request, env.timeout)
    if trace and reply == "ERR bad request" then  -- older service does not understand AIPT
      -- Do not start a second socket round-trip from the input path. Future requests use AIP3/4.
      env.trace_id = nil
    end
    if not reply or reply:sub(1, 3) == "ERR" then return nil end
    if not reply:match("\tlate$") then  -- generation ran out of time: ask again next time
      if env.cache_n >= 256 then env.cache, env.cache_n = {}, 0 end
      env.cache[key], env.cache_n = { reply = reply, trace = trace }, env.cache_n + 1
    end
  end

  local n = #slots + #cors
  local order_s, margin, gen_s = reply:match("^([%d ]*)\t?([^\t]*)\t?(.*)$")
  margin = tonumber(margin)
  local order, seen = {}, {}
  for d in (order_s or ""):gmatch("%d+") do
    local j = tonumber(d) + 1
    if j > n or seen[j] then return nil end
    seen[j] = true
    order[#order + 1] = j
  end
  if #order ~= n then return nil end

  local out = { table.unpack(buf) }
  if rerank_own then
    local k = 0
    for _, j in ipairs(order) do
      if j <= #slots then
        k = k + 1
        out[slots[k]] = buf[slots[j]]
      end
    end
  end
  local own = {}  -- Rime's whole-input candidates in the order shown
  for k, i in ipairs(slots) do own[k] = out[i] end
  -- The best correction: first only if clearly ahead of Rime's best (margin), else second when it
  -- ranks within the first `correction_show` with the (lower) showing penalty.
  local cor
  for pos, j in ipairs(order) do
    if j > #slots then
      local c = cors[j - #slots]
      local at
      -- A short abbreviation is ambiguous. Promote only a correction that leaves
      -- the non-empty phrase before the last three characters untouched.
      local allow_first = true
      if c.initials then
        if not margin or margin < 3 or not own[1] then break end
        allow_first = same_phrase_prefix(c.text, own[1].text)
      end
      if #slots == 0 then
        at = math.min(2, #out + 1)  -- never ahead of Rime's own first (e.g. an English word)
      elseif allow_first and pos == 1 and margin and margin > env.cor_first_margin then
        at = slots[1]
      elseif pos <= env.cor_show and (not env.cor_min_margin or not margin or margin >= env.cor_min_margin) then
        at = slots[math.max(pos, 2)] or (slots[#slots] + 1)
      end
      if at then
        cor = Candidate("aipinyin", seg.start, seg._end, c.text, "〔" .. c.variant .. "〕")
        table.insert(out, at, cor)
      end
      break
    end
  end
  -- Text the model generated for the input (Rime did not offer it). The server sorted it together
  -- with Rime's whole-input candidates; p is its place in that joint list (0 = first).
  local function index_of(c)
    for i, x in ipairs(out) do
      if x == c then return i end
    end
  end
  local n_gen, prev = 0, nil  -- generated ones so far (in joint order), the last one inserted
  for p, text in (gen_s or ""):gmatch("(%d+):(%S+)") do
    local before = tonumber(p) - n_gen  -- Rime's own candidates ahead of it
    n_gen = n_gen + 1
    local dup = false
    for _, c in ipairs(out) do
      if c.text == text then dup = true break end
    end
    if not dup then
      local at
      if before < #own then
        at = index_of(own[before + 1])
      elseif prev then
        at = math.max(index_of(prev), #own > 0 and index_of(own[#own]) or 0) + 1
      elseif #own > 0 then
        at = index_of(own[#own]) + 1
      else  -- never ahead of Rime's own first when it is not Chinese (e.g. an English word)
        at = han_only(out[1] and out[1].text or "") and 1 or 2
      end
      -- A shown correction stays ahead: with a typo, generated text only spells the typo.
      if cor and at <= index_of(cor) then at = index_of(cor) + 1 end
      prev = Candidate("aipinyin", seg.start, seg._end, text, "〔AI〕")
      table.insert(out, math.min(at, #out + 1), prev)
    end
  end
  if trace and seg.start == 0 and seg._end == #context.input then
    env.trace, env.trace_input = trace, context.input
  end
  return out
end

local function complete(out, env)
  local ctx = env.engine.context
  local seg, keys = ctx.composition:back(), ctx.input
  if #out < 2 or not seg or not seg:has_tag("abc") or seg.start ~= 0 or seg._end ~= #keys
      or not keys:match("^[a-z][a-z][a-z]?$") or ctx:get_option("ascii_mode") then return end
  local expires = tonumber(ctx:get_property("aipinyin_complete_until")) or 0
  if client.now_ms() > expires then return end
  for word, py in ctx:get_property("aipinyin_hints"):gmatch("([^:\t]+):([a-z]+)") do
    if #py >= #keys + 2 and py:sub(1, #keys) == keys then
      for i, c in ipairs(out) do
        if c.text == word then
          if i <= 3 then return end
          table.remove(out, i)
          break
        end
      end
      table.insert(out, 3, Candidate("aipinyin_completion", 0, #keys, word, "〔补全〕"))
      return
    end
  end
end

function M.func(input, env)
  local seg = env.engine.context.composition:back()
  if seg and seg:has_tag("prediction") then
    -- This filter follows the emoji/variant filters and precedes the final uniquifier. Words only, no emoji,
    -- and no more than fit on the page: the panel and numeric selection see the same candidates.
    local seen, n = {}, 0
    for cand in input:iter() do
      if not seen[cand.text] and han_only(cand.text) then
        seen[cand.text] = true
        n = n + 1
        yield(cand)
        if n == env.predict_limit then break end
      end
    end
    return
  end
  local buf, flushed = {}, false
  local function flush()
    local out
    if client then
      local ok, res = pcall(rerank, buf, env)
      if ok then out = res else log.warning("aipinyin: " .. tostring(res)) end
    end
    out = out or buf
    if client and env.complete then complete(out, env) end
    for _, c in ipairs(out) do yield(c) end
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

-- 联想: after a commit made with space or a digit that ends in a Chinese character, the server's
-- guesses at what comes next are shown in an empty segment tagged "prediction" and "placeholder"
-- (librime keeps and translates such a segment; librime-predict works the same way). 1-9 pick one
-- and space the first (unless predict_space_selects is false) and commit it (and predict again, up
-- to predict_max_chain times in a row); Escape closes them; any other key closes them and then does
-- what it always does (Enter, punctuation, letters, BackSpace reach the application or Rime as if
-- nothing had been shown). So do space and digits within predict_guard_ms: nobody reads the menu that
-- fast, the key was meant as a plain space or digit.

local function ends_with_han(s)
  local cp
  for _, c in utf8.codes(s) do cp = c end
  return cp ~= nil and ((cp >= 0x4E00 and cp <= 0x9FFF) or (cp >= 0x3400 and cp <= 0x4DBF))
end

local P = {}  -- key processor, first in engine/processors

local function predict(ctx, env)
  local c = env.committed
  env.committed = nil  -- also stops the update below from coming back here
  if not c or not ctx.composition:empty() or ctx.input ~= "" then return end
  if env.key ~= "space" and env.key ~= "digit" then
    env.chain = 0
    return
  end
  env.chain = c.prediction and env.chain + 1 or 0
  if env.chain >= env.max_chain then
    env.chain = 0
    return
  end
  if ctx:get_option("ascii_mode") or not ends_with_han(c.text) then return end
  local text = tail(ctx:get_property("aipinyin_context") .. env.history, env.ctx_chars)
  local deadline = client.now_ms() + env.timeout
  local head = env.complete and "AIPY" or "AIPP"
  local request, trace = traced_request(env, head .. "\t" .. deadline .. "\t" .. clean(text) .. "\n")
  local reply = client.request(env.socket, request, env.timeout)
  if trace and reply == "ERR bad request" then env.trace_id = nil end
  if not reply or reply == "" or reply:sub(1, 3) == "ERR" then return end
  if env.complete then
    local hints, words = {}, {}
    for word, py in reply:gmatch("([^:\t]+):([a-z]*)") do
      words[#words + 1] = word
      if #words <= 3 and py ~= "" then hints[#hints + 1] = word .. ":" .. py end
    end
    ctx:set_property("aipinyin_hints", table.concat(hints, "\t"))
    reply = table.concat(words, "\t")
  end
  ctx:set_property("aipinyin_predictions", reply)
  if env.log_selected then ctx:set_property("aipinyin_prediction_trace", trace or "") end
  local seg = Segment(0, 0)
  seg.tags = Set({ "prediction", "placeholder" })
  ctx.composition:push_back(seg)
  ctx.input = ""  -- compose again: the translators fill the new segment
  env.shown_at = client.now_ms()
end

function P.init(env)
  local cfg = env.engine.schema.config
  env.on = cfg:get_bool("aipinyin/predict") == true and client ~= nil
  env.complete = cfg:get_bool("aipinyin/predict_complete") == true
  init_trace(env, cfg)
  env.timeout = cfg:get_int("aipinyin/predict_timeout_ms") or 50
  env.max_chain = cfg:get_int("aipinyin/predict_max_chain") or 3
  env.space_picks = cfg:get_bool("aipinyin/predict_space_selects") ~= false
  env.guard, env.shown_at = cfg:get_int("aipinyin/predict_guard_ms") or 300, 0
  env.ctx_chars = cfg:get_int("aipinyin/context_chars") or 32
  env.idle = cfg:get_int("aipinyin/idle_reset_s") or 300
  env.socket = os.getenv("AIPINYIN_SOCKET")
      or ((os.getenv("XDG_RUNTIME_DIR") or "/tmp") .. "/aipinyin.sock")
  env.history, env.last_commit, env.chain, env.commits = "", 0, 0, 0
  if not env.on then return end
  local context = env.engine.context
  env.commit_conn = context.commit_notifier:connect(function(ctx)
    if env.complete then ctx:set_property("aipinyin_complete_until", "") end
    local text = ctx:get_commit_text()
    local now = os.time()
    local given = ctx:get_property("aipinyin_context")
    if now - env.last_commit > env.idle or given ~= env.given then env.history = "" end
    env.given = given  -- a context handed in by a test: what is committed after it is appended
    env.history = tail(env.history .. text, env.ctx_chars)
    env.last_commit = now
    env.commits = env.commits + 1
    env.committed = { text = text, prediction = env.picking == true }
  end)
  env.update_conn = context.update_notifier:connect(function(ctx)
    local ok, err = pcall(predict, ctx, env)
    if not ok then log.warning("aipinyin predict: " .. tostring(err)) end
  end)
end

function P.fini(env)
  if env.commit_conn then env.commit_conn:disconnect() end
  if env.update_conn then env.update_conn:disconnect() end
end

function P.func(key, env)
  if not env.on or key:release() then return 2 end
  local kc = key.keycode
  local plain = not key:ctrl() and not key:alt()
  env.key = (plain and kc == 0x20) and "space" or (plain and kc >= 0x30 and kc <= 0x39) and "digit" or "other"
  local ctx = env.engine.context
  local comp = ctx.composition
  if comp:empty() or not comp:back():has_tag("prediction") then
    if env.complete and comp:empty() then ctx:set_property("aipinyin_complete_until", "") end
    return 2
  end
  local pick = (env.key == "digit" and kc ~= 0x30) and kc - 0x31 or (env.key == "space" and env.space_picks) and 0 or nil
  if pick and client.now_ms() - env.shown_at >= env.guard and comp:back():get_candidate_at(pick) then
    local n = env.commits
    env.picking = true
    ctx:select(pick)
    if env.commits == n then ctx:commit() end  -- without auto-commit, selecting only confirms
    env.picking = false
    return 1
  end
  ctx:clear()
  if env.complete and plain and kc >= 0x61 and kc <= 0x7a then
    ctx:set_property("aipinyin_complete_until", tostring(client.now_ms() + 5000))
  end
  return kc == 0xff1b and 1 or 2  -- Escape only closes; the rest carries on as usual
end

local T = {}  -- translator for the prediction segment

function T.func(_, seg, env)
  if not seg:has_tag("prediction") then return end
  for text in env.engine.context:get_property("aipinyin_predictions"):gmatch("[^\t]+") do
    yield(Candidate("prediction", seg.start, seg._end, text, ""))
  end
end

M.predict_processor = P
M.predict_translator = T

return M
