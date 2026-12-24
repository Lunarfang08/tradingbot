//+------------------------------------------------------------------+
//| RaflayExnessEA.mq5                                               |
//| Exness / MT5 EA — price_move demo (Quotex/Binance) + RSI signal  |
//+------------------------------------------------------------------+
#property copyright "RAFLAY / DELOVINA"
#property version   "1.18"
#property strict

#include "Indicators.mqh"
#include "Risk.mqh"
#include "Filters.mqh"
#include "Notify.mqh"

input long   MagicNumber           = 26042201;
input string SymbolList            = "EURUSD,GBPUSD,USDJPY";
// agent = Python Sentinel desk approves every entry (same architecture as Quotex/Binance).
// price_move = legacy autonomous EA (NOT for client handoff — can spam).
input string EntryMode             = "agent";
input int    LookbackSeconds       = 60;
input double MinMoveBps            = 8.0;    // aligned with agents.yaml exness floor
input int    EntryCooldownSeconds  = 30;    // anti-double-click only
input ENUM_TIMEFRAMES TradeTF      = PERIOD_M15;  // ATR / structure TF aligned with strategy doc
input int    RiskPercentX100       = 25;    // 0.25% of equity per trade
input double MaxLot                = 0.10;  // hard cap — never allow wild BTC lots again
input double SL_ATR_Mult           = 1.8;
input double TP_RR                 = 2.2;   // 1:2.2 reward:risk
input bool   TrailingEnabled       = true;
input double TrailingATR_Mult      = 1.2;
input int    TrailingTimerSeconds  = 15;    // heartbeat / trail only — never places entries
input int    MaxSpreadPoints       = 40;    // allow majors + BTC spreads on demo
input bool   NewsFilterEnabled     = true;
input int    NewsPauseMinutes      = 30;
input string NewsCalendarFile      = "news_calendar.csv";
input string NewsCurrencies        = "USD,EUR,GBP";
input bool   SessionFilterEnabled  = false; // disabled so timed runs (1h/4h/5h) and BTC work 24/7
input int    SessionStartHour      = 0;
input int    SessionEndHour        = 24;
input int    MaxOpenTrades         = 1;     // per symbol (allows concurrent trades across symbols)
input double MinProfitProbabilityPercent = 0.0;  // same as Quotex/Binance demo (0 = do not block)
input double DailyLossPercent      = 0.0;   // 0 = no next-day lockout after losses
input double MaxDrawdownPercent    = 0.0;   // 0 = disabled on demo (MaxLot + SL protect equity)
input int    MaxConsecutiveLosses  = 0;     // 0 = do not stop after a losing streak
input int    PauseSecondsAfterLoss = 0;     // 0 = no post-loss pause
input bool   CloseOnOpposite       = true;
// STRATEGY.md: hedging / grid / martingale stay OFF — Init refuses if enabled
input bool   HedgingEnabled        = false;
input bool   GridEnabled           = false;
input bool   MartingaleEnabled     = false;
input bool   TelegramEnabled       = false;
input string TelegramBotToken      = "";
input string TelegramChatId        = "";
input int    RSI_Period            = 14;
input int    EMA_Fast              = 9;
input int    EMA_Slow              = 21;
input bool   BollingerFilter       = true;
input int    BB_Period             = 20;
input double BB_Std                = 2.0;

datetime g_last_bar_time = 0;
datetime g_last_status_write = 0;
datetime g_last_entry_time = 0;
datetime g_last_move_eval = 0;
datetime g_desk_loaded = 0;
datetime g_pause_until = 0;
string   g_last_agent_cmd_id = "";

// Dashboard desk filters (synced by Python bridge → MQL5/Files/raflay_desk_controls.ini)
double g_desk_min_move = 0.0;
double g_desk_min_conf = 0.0;
bool   g_desk_trading_enabled = true;
bool   g_desk_have_file = false;
bool   g_desk_force_agent = true;  // dashboard always publishes entry_mode=agent
string g_desk_assets = "";
string g_desk_entry_mode = "agent";

#define PM_MAX_SAMPLES 320
datetime g_pm_ts[];
double   g_pm_px[];
int      g_pm_count = 0;

string Exness_IniValue(const string raw, const string key)
{
   string needle = key + "=";
   int start = 0;
   int len = StringLen(raw);
   while(start <= len)
   {
      int nl = StringFind(raw, "\n", start);
      if(nl < 0) nl = len;
      string line = StringSubstr(raw, start, nl - start);
      StringTrimLeft(line);
      StringTrimRight(line);
      if(StringFind(line, "\r") >= 0)
         StringReplace(line, "\r", "");
      if(StringFind(line, needle) == 0)
         return StringSubstr(line, StringLen(needle));
      if(nl >= len) break;
      start = nl + 1;
   }
   return "";
}

void Exness_LoadDeskControls()
{
   if(TimeCurrent() - g_desk_loaded < 3 && g_desk_loaded > 0)
      return;
   g_desk_loaded = TimeCurrent();
   string fname = "raflay_desk_controls.ini";
   int h = FileOpen(fname, FILE_READ|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE)
      h = FileOpen(fname, FILE_READ|FILE_TXT|FILE_ANSI|FILE_COMMON);
   if(h == INVALID_HANDLE)
   {
      g_desk_have_file = false;
      return;
   }
   string raw = "";
   while(!FileIsEnding(h))
   {
      string chunk = FileReadString(h);
      if(StringLen(chunk) > 0)
         raw += chunk + "\n";
   }
   FileClose(h);
   if(StringLen(raw) < 8)
   {
      g_desk_have_file = false;
      return;
   }
   g_desk_have_file = true;
   string v_move = Exness_IniValue(raw, "min_move_bps");
   string v_conf = Exness_IniValue(raw, "min_confidence");
   string v_trade = Exness_IniValue(raw, "trading_enabled");
   string v_assets = Exness_IniValue(raw, "assets");
   string v_mode = Exness_IniValue(raw, "entry_mode");
   if(StringLen(v_move) > 0)
      g_desk_min_move = StringToDouble(v_move);
   if(StringLen(v_conf) > 0)
      g_desk_min_conf = StringToDouble(v_conf);
   if(StringLen(v_trade) > 0)
      g_desk_trading_enabled = (StringToInteger(v_trade) != 0);
   g_desk_assets = v_assets;
   if(StringLen(v_mode) > 0)
   {
      StringToLower(v_mode);
      g_desk_entry_mode = v_mode;
      g_desk_force_agent = (v_mode != "price_move" && v_mode != "pricemove" && v_mode != "move");
   }
}

double Exness_EffectiveMinMoveBps()
{
   double base = MinMoveBps;
   if(g_desk_have_file && g_desk_min_move > 0)
      base = g_desk_min_move;
   // In agent mode Python already applies all strategy & threshold filters.
   if(Exness_IsAgentMode())
      return MathMax(0.05, base);
   double conf = (g_desk_have_file && g_desk_min_conf > 0) ? g_desk_min_conf : 0.65;
   double scale = MathMax(1.0, conf / 0.65);
   return MathMax(0.05, base * scale);
}

double Exness_LotConfidenceMult()
{
   double conf = (g_desk_have_file && g_desk_min_conf > 0) ? g_desk_min_conf : 0.65;
   return MathMax(0.50, MathMin(1.0, 1.30 - conf * 0.50));
}

bool Exness_SymbolAllowed()
{
   if(!g_desk_have_file || StringLen(g_desk_assets) == 0)
      return true;
   string needle = "," + _Symbol + ",";
   string hay = "," + g_desk_assets + ",";
   StringReplace(hay, " ", "");
   StringReplace(needle, " ", "");
   if(StringFind(hay, needle) >= 0)
      return true;
   // Allow bare symbol match against "m" suffix variants (EURUSD ↔ EURUSDm)
   string bare = _Symbol;
   if(StringLen(bare) > 1 && StringGetCharacter(bare, StringLen(bare) - 1) == 'm')
      bare = StringSubstr(bare, 0, StringLen(bare) - 1);
   string needle2 = "," + bare + ",";
   string needle3 = "," + bare + "m,";
   return (StringFind(hay, needle2) >= 0 || StringFind(hay, needle3) >= 0);
}

bool Exness_DeskAllowsTrading()
{
   Exness_LoadDeskControls();
   if(g_desk_have_file && !g_desk_trading_enabled)
      return false;
   if(!Exness_SymbolAllowed())
      return false;
   return true;
}

bool Exness_IsPriceMoveMode();
bool Exness_IsAgentMode();

void Exness_WriteStatusHeartbeat(const string state, const string last_signal)
{
   // Python bridge copies MQL5/Files/raflay_exness_status.json → logs/runtime/exness.json
   // Effective mode (desk can force agent even when chart input still says price_move).
   string mode = Exness_IsAgentMode() ? "agent" : (Exness_IsPriceMoveMode() ? "price_move" : EntryMode);
   int h = FileOpen("raflay_exness_status.json", FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE)
      return;
   string demo = (AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO) ? "true" : "false";
   string emergency = Risk_EmergencyStopActive() ? "true" : "false";
   bool spread_blocked = (state == "blocked_spread");
   string alert = spread_blocked ? "spread too wide" : "";
   int opens = Risk_CountOpen(MagicNumber);
   int total_opens = Risk_CountOpenTotal(MagicNumber);
   string json = StringFormat(
      "{\"platform\":\"exness\",\"state\":\"%s\",\"updated_at\":\"%s\",\"demo\":%s,"
      "\"emergency_stop\":%s,\"open_count\":%d,\"total_open_count\":%d,\"symbol\":\"%s\",\"magic\":%d,"
      "\"connected\":%s,\"entry_mode\":\"%s\",\"last_signal\":{\"asset\":\"%s\",\"side\":\"%s\"},"
      "\"healthy\":%s,\"alerts\":[\"%s\"]}",
      state,
      TimeToString(TimeGMT(), TIME_DATE|TIME_SECONDS),
      demo,
      emergency,
      opens,
      total_opens,
      _Symbol,
      MagicNumber,
      TerminalInfoInteger(TERMINAL_CONNECTED) ? "true" : "false",
      mode,
      _Symbol,
      last_signal,
      (StringCompare(demo, "true") == 0 && StringCompare(emergency, "false") == 0 && !spread_blocked) ? "true" : "false",
      alert
   );
   FileWriteString(h, json);
   FileClose(h);
   h = FileOpen("raflay_exness_status.json", FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_COMMON);
   if(h != INVALID_HANDLE)
   {
      FileWriteString(h, json);
      FileClose(h);
   }
}

bool Exness_TryEntry(const int signal, const string reason); // forward decl (agent consume calls it)

bool Exness_IsPriceMoveMode()
{
   // Dashboard desk file wins: entry_mode=agent disables autonomous scalping.
   if(g_desk_have_file && g_desk_force_agent)
      return false;
   string m = EntryMode;
   StringToLower(m);
   return (m == "price_move" || m == "pricemove" || m == "move");
}

bool Exness_IsAgentMode()
{
   if(g_desk_have_file && g_desk_force_agent)
      return true;
   // Default / safe path — anything that is not explicit price_move uses agent gating.
   return !Exness_IsPriceMoveMode();
}

void Exness_WriteTickFile()
{
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick) || tick.bid <= 0)
      return;
   double mid = (tick.bid + tick.ask) * 0.5;
   // Wall-clock-ish stamp (broker time) — Python also trusts file mtime.
   double ts = (double)TimeGMT();
   string js = StringFormat(
      "{\"symbol\":\"%s\",\"bid\":%.8f,\"ask\":%.8f,\"mid\":%.8f,\"ts\":%.0f}",
      _Symbol, tick.bid, tick.ask, mid, ts);
   int h = FileOpen("raflay_exness_tick.json", FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(h != INVALID_HANDLE)
   {
      FileWriteString(h, js);
      FileClose(h);
   }
   h = FileOpen("raflay_exness_tick.json", FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_COMMON);
   if(h != INVALID_HANDLE)
   {
      FileWriteString(h, js);
      FileClose(h);
   }
}

void Exness_WriteAgentAck(const string cmd_id, const string result)
{
   string body = "id=" + cmd_id + "\n"
      + "result=" + result + "\n"
      + "symbol=" + _Symbol + "\n"
      + "ts=" + IntegerToString((int)TimeCurrent()) + "\n";
   int h = FileOpen("raflay_agent_ack.ini", FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(h != INVALID_HANDLE)
   {
      FileWriteString(h, body);
      FileClose(h);
   }
   h = FileOpen("raflay_agent_ack.ini", FILE_WRITE|FILE_TXT|FILE_ANSI|FILE_COMMON);
   if(h != INVALID_HANDLE)
   {
      FileWriteString(h, body);
      FileClose(h);
   }
}

bool Exness_ConsumeAgentCommand()
{
   string fname = "raflay_agent_command.ini";
   int h = FileOpen(fname, FILE_READ|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE)
      h = FileOpen(fname, FILE_READ|FILE_TXT|FILE_ANSI|FILE_COMMON);
   if(h == INVALID_HANDLE)
      return false;
   string raw = "";
   while(!FileIsEnding(h))
   {
      string chunk = FileReadString(h);
      if(StringLen(chunk) > 0)
         raw += chunk + "\n";
   }
   FileClose(h);
   if(StringLen(raw) < 8)
      return false;

   string cmd_id = Exness_IniValue(raw, "id");
   string action = Exness_IniValue(raw, "action");
   string symbol = Exness_IniValue(raw, "symbol");
   StringToUpper(action);
   if(StringLen(cmd_id) > 0 && cmd_id == g_last_agent_cmd_id)
      return false;
   if(StringLen(symbol) > 0)
   {
      string want = symbol;
      string have = _Symbol;
      StringToUpper(want);
      StringToUpper(have);
      if(want != have && want + "M" != have && want != have + "M")
         return false; // leave file for the matching chart EA
   }
   int signal = 0;
   if(action == "BUY" || action == "CALL")
      signal = 1;
   else if(action == "SELL" || action == "PUT")
      signal = -1;
   else
   {
      FileDelete(fname);
      FileDelete(fname, FILE_COMMON);
      Exness_WriteAgentAck(cmd_id, "ignored_action");
      return false;
   }

   bool ok = Exness_TryEntry(signal, "agent:" + cmd_id);
   g_last_agent_cmd_id = cmd_id;
   FileDelete(fname);
   FileDelete(fname, FILE_COMMON);
   Exness_WriteAgentAck(cmd_id, ok ? "filled" : "rejected");
   return ok;
}

double Exness_MidPrice()
{
   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick) || tick.bid <= 0 || tick.ask < tick.bid)
      return 0;
   return 0.5 * (tick.bid + tick.ask);
}

void Exness_PriceMoveObserve(const double price)
{
   datetime now = TimeCurrent();
   if(price <= 0)
      return;
   // Sparse Sunday FX ticks must NOT wipe the window every 15s (that blocked all entries).
   if(g_pm_count > 0 && (now - g_pm_ts[g_pm_count - 1] > 120))
   {
      g_pm_count = 0;
   }
   if(g_pm_count >= PM_MAX_SAMPLES)
   {
      for(int i = 1; i < g_pm_count; i++)
      {
         g_pm_ts[i - 1] = g_pm_ts[i];
         g_pm_px[i - 1] = g_pm_px[i];
      }
      g_pm_count = PM_MAX_SAMPLES - 1;
   }
   ArrayResize(g_pm_ts, g_pm_count + 1);
   ArrayResize(g_pm_px, g_pm_count + 1);
   g_pm_ts[g_pm_count] = now;
   g_pm_px[g_pm_count] = price;
   g_pm_count++;
   // Drop samples older than lookback (keep at least the first inside the window)
   int lookback = MathMax(5, LookbackSeconds);
   while(g_pm_count > 1 && g_pm_ts[1] <= now - lookback)
   {
      for(int j = 1; j < g_pm_count; j++)
      {
         g_pm_ts[j - 1] = g_pm_ts[j];
         g_pm_px[j - 1] = g_pm_px[j];
      }
      g_pm_count--;
   }
}

// Returns move in bps, or EMPTY_VALUE while warming up.
double Exness_PriceMoveBps()
{
   if(g_pm_count < 2)
      return EMPTY_VALUE;
   datetime now = TimeCurrent();
   int lookback = MathMax(5, LookbackSeconds);
   if(now - g_pm_ts[0] < lookback)
      return EMPTY_VALUE;
   double anchor = g_pm_px[0];
   double price = g_pm_px[g_pm_count - 1];
   if(anchor <= 0 || price <= 0)
      return EMPTY_VALUE;
   return 10000.0 * (price / anchor - 1.0);
}

// Mean-reversion like Quotex demo: BUY after a drop, SELL after a rise.
int Exness_PriceMoveSignal(const double move_bps)
{
   if(move_bps == EMPTY_VALUE)
      return 0;
   double thr = Exness_EffectiveMinMoveBps();
   if(move_bps <= -thr)
      return 1;
   if(move_bps >= thr)
      return -1;
   return 0;
}

bool Exness_TryEntry(const int signal, const string reason)
{
   if(signal == 0)
      return false;
   if(TimeCurrent() < g_pause_until)
   {
      Print("Exness careful pause until ", g_pause_until);
      return false;
   }
   if(EntryCooldownSeconds > 0 && TimeCurrent() - g_last_entry_time < EntryCooldownSeconds)
      return false;
   if(CloseOnOpposite)
      Risk_CloseOpposite(MagicNumber, signal);
   // A netting order would change the existing position, including its protective stops.
   if(AccountInfoInteger(ACCOUNT_MARGIN_MODE) != ACCOUNT_MARGIN_MODE_RETAIL_HEDGING
      && PositionSelect(_Symbol))
      return false;
   if(!Risk_AllowNewTrade(MagicNumber, MaxOpenTrades, DailyLossPercent, MaxDrawdownPercent, MaxConsecutiveLosses))
      return false;
   if(MinProfitProbabilityPercent > 0 && !Risk_ProfitSupported(MagicNumber, signal, MinProfitProbabilityPercent))
      return false;

   MqlTick tick;
   if(!SymbolInfoTick(_Symbol, tick) || tick.bid <= 0 || tick.ask < tick.bid)
   {
      Print("Exness entry skip: no tick on ", _Symbol);
      return false;
   }
   double atr = Indicators_ATR(TradeTF, 14, 1);
   double point = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   if(point <= 0) point = _Point;
   double stop_level = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * point;
   // ATR can be 0 on thin symbols — fall back to a small point distance so demo still fills.
   double atr_sl = (atr > 0) ? atr * SL_ATR_Mult : 50 * point;
   double sl_dist = MathMax(MathMax(atr_sl, 30 * point), stop_level + tick.ask - tick.bid + point);
   double tp_dist = sl_dist * TP_RR;
   // RiskPercentX100 = 100 means 1.00% of equity; Risk_LotFromPercent takes a fraction (0.01)
   // Dashboard confidence also shrinks size (careful mode parity with Quotex/Binance).
   double lot = Risk_LotFromPercent(RiskPercentX100 / 10000.0, sl_dist) * Exness_LotConfidenceMult();
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vstep = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   if(MaxLot > 0) lot = MathMin(lot, MaxLot);  // hard safety cap
   if(vmax > 0) lot = MathMin(lot, vmax);
   if(vstep > 0) lot = MathFloor(lot / vstep) * vstep;
   if(lot < vmin) lot = vmin;
   if(lot <= 0)
   {
      lot = vmin;
      Print("Exness lot fallback to min volume=", lot, " atr=", atr);
   }
   if(lot <= 0)
   {
      Print("Exness entry skip: lot=0 on ", _Symbol);
      return false;
   }

   double price = (signal > 0) ? tick.ask : tick.bid;
   double sl = (signal > 0) ? price - sl_dist : price + sl_dist;
   double tp = (signal > 0) ? price + tp_dist : price - tp_dist;

   MqlTradeRequest req;
   MqlTradeResult  res;
   ZeroMemory(req);
   ZeroMemory(res);
   req.action   = TRADE_ACTION_DEAL;
   req.symbol   = _Symbol;
   req.volume   = lot;
   req.type     = (signal > 0) ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
   req.price    = price;
   req.sl       = NormalizeDouble(sl, _Digits);
   req.tp       = NormalizeDouble(tp, _Digits);
   req.deviation = 20;
   req.magic    = MagicNumber;
   req.comment  = reason;
   if(!Risk_SendMarket(req, res))
      return false;
   g_last_entry_time = TimeCurrent();
   Print("Exness demo ENTRY ", _Symbol, " deal=", res.deal, " volume=", res.volume,
         " price=", res.price, " SL=", req.sl, " TP=", req.tp, " reason=", reason);
   if(TelegramEnabled)
      Notify_Send(StringFormat("Exness ENTRY %s %s lot=%.2f SL=%.5f TP=%.5f",
                               _Symbol, (signal > 0 ? "BUY" : "SELL"), res.volume, req.sl, req.tp));
   return true;
}

int OnInit()
{
   // Demo only: refuse to run on a real account until the project owner enables live trading.
   if(AccountInfoInteger(ACCOUNT_TRADE_MODE) != ACCOUNT_TRADE_MODE_DEMO)
   {
      Print("RaflayExnessEA REFUSED: account is not a demo account. Live trading is locked (allow_live_trading=false).");
      return(INIT_FAILED);
   }
   if(HedgingEnabled || GridEnabled || MartingaleEnabled)
   {
      Print("RaflayExnessEA REFUSED: Hedging/Grid/Martingale must stay false (docs/STRATEGY.md).");
      return(INIT_FAILED);
   }
   if(!MathIsValidNumber(MinProfitProbabilityPercent)
      || MinProfitProbabilityPercent < 0 || MinProfitProbabilityPercent > 100)
      return(INIT_PARAMETERS_INCORRECT);
   if(!MathIsValidNumber(MinMoveBps) || MinMoveBps < 0 || MinMoveBps > 100)
      return(INIT_PARAMETERS_INCORRECT);
   ArrayResize(g_pm_ts, 0);
   ArrayResize(g_pm_px, 0);
   g_pm_count = 0;
   Exness_LoadDeskControls();
   Print("RaflayExnessEA 1.18 demo init ", _Symbol, " mode=", EntryMode,
         " MinMoveBps=", MinMoveBps,
         " effective_need>=", Exness_EffectiveMinMoveBps(),
         " desk_move=", g_desk_min_move, " desk_conf=", g_desk_min_conf,
         " desk_assets=", g_desk_assets,
         " lookback=", LookbackSeconds,
         " cooldown=", EntryCooldownSeconds, " Magic=", MagicNumber,
         " connected=", TerminalInfoInteger(TERMINAL_CONNECTED),
         " trade_allowed=", Risk_DemoTradingAllowed());
   if(TelegramEnabled)
      Notify_Configure(TelegramBotToken, TelegramChatId);
   // Heartbeat / trailing only — never places entries from the timer.
   int timer_s = MathMax(5, TrailingTimerSeconds);
   if(!EventSetTimer(timer_s))
      Print("EventSetTimer failed err=", GetLastError());
   Exness_WriteStatusHeartbeat("starting", "FLAT");
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("RaflayExnessEA deinit reason=", reason);
}

void OnTick()
{
   // Always publish ticks so the Python agent desk can decide (Quotex/Binance parity).
   Exness_LoadDeskControls();
   Exness_WriteTickFile();

   if(Risk_EmergencyStopActive())
   {
      Risk_CloseAllMagic(MagicNumber);
      if(TimeCurrent() - g_last_status_write >= 10)
      {
         Exness_WriteStatusHeartbeat("emergency_stop", "FLAT");
         g_last_status_write = TimeCurrent();
      }
      return;
   }
   if(!Risk_DemoTradingAllowed())
   {
      if(TimeCurrent() - g_last_status_write >= 15)
      {
         Print("Exness blocked: demo/trade flags off connected=",
               TerminalInfoInteger(TERMINAL_CONNECTED),
               " terminal_trade=", TerminalInfoInteger(TERMINAL_TRADE_ALLOWED),
               " ea_trade=", MQLInfoInteger(MQL_TRADE_ALLOWED));
         Exness_WriteStatusHeartbeat("blocked_trade_flags", "FLAT");
         g_last_status_write = TimeCurrent();
      }
      return;
   }
   if(!Exness_DeskAllowsTrading())
   {
      if(TimeCurrent() - g_last_status_write >= 15)
      {
         if(g_desk_have_file && !g_desk_trading_enabled)
            Print("Exness blocked: dashboard trading_enabled=0");
         else
            Print("Exness blocked: symbol ", _Symbol, " not in dashboard assets=", g_desk_assets);
         Exness_WriteStatusHeartbeat("blocked_desk_filters", "FLAT");
         g_last_status_write = TimeCurrent();
      }
      return;
   }
   if(SessionFilterEnabled && !Filters_InSession(SessionStartHour, SessionEndHour))
      return;
   if(Filters_SpreadTooWide(_Symbol, MaxSpreadPoints))
   {
      if(TimeCurrent() - g_last_status_write >= 15)
      {
         Print("Exness blocked: spread too wide on ", _Symbol,
               " spread_points=", SymbolInfoInteger(_Symbol, SYMBOL_SPREAD),
               " max_points=", MaxSpreadPoints);
         Exness_WriteStatusHeartbeat("blocked_spread", "FLAT");
         g_last_status_write = TimeCurrent();
      }
      return;
   }
   if(NewsFilterEnabled && Filters_NewsPause(NewsPauseMinutes, NewsCalendarFile, NewsCurrencies))
      return;

   // ---- Agent mode (default): EA only executes Python-approved commands ----
   if(Exness_IsAgentMode())
   {
      Exness_ConsumeAgentCommand();
      if(TimeCurrent() - g_last_status_write >= 15)
      {
         Exness_WriteStatusHeartbeat("agent_waiting", "FLAT");
         g_last_status_write = TimeCurrent();
      }
      return;
   }

   // ---- Legacy autonomous price_move (explicit EntryMode=price_move only) ----
   if(Exness_IsPriceMoveMode())
   {
      double mid = Exness_MidPrice();
      Exness_PriceMoveObserve(mid);
      if(TimeCurrent() == g_last_move_eval)
         return;
      g_last_move_eval = TimeCurrent();
      double move = Exness_PriceMoveBps();
      if(move == EMPTY_VALUE)
      {
         if(TimeCurrent() - g_last_status_write >= 20)
         {
            Print("Exness warming price_move samples=", g_pm_count, "/", LookbackSeconds, "s");
            Exness_WriteStatusHeartbeat("warming", "FLAT");
            g_last_status_write = TimeCurrent();
         }
         return;
      }
      int signal = Exness_PriceMoveSignal(move);
      if(signal == 0)
      {
         if(TimeCurrent() - g_last_status_write >= 20)
         {
            Print("Exness waiting move=", DoubleToString(move, 3), "bps need>=",
                  DoubleToString(Exness_EffectiveMinMoveBps(), 3));
            Exness_WriteStatusHeartbeat("waiting_price_move", "FLAT");
            g_last_status_write = TimeCurrent();
         }
         return;
      }
      string side = (signal > 0) ? "BUY" : "SELL";
      Exness_TryEntry(signal, StringFormat("price_move_%.2fbps", move));
      if(TimeCurrent() - g_last_status_write >= 10)
      {
         Exness_WriteStatusHeartbeat("running", side);
         g_last_status_write = TimeCurrent();
      }
      return;
   }
}

void OnTimer()
{
   Exness_LoadDeskControls();
   double consec_before = GlobalVariableGet("RaflayConsecLoss");
   Risk_UpdateConsecLosses(MagicNumber);
   double consec_after = GlobalVariableGet("RaflayConsecLoss");
   if(PauseSecondsAfterLoss > 0 && consec_after > consec_before)
      g_pause_until = TimeCurrent() + PauseSecondsAfterLoss;
   Exness_WriteTickFile();
   if(Risk_EmergencyStopActive())
   {
      Risk_CloseAllMagic(MagicNumber);
      Exness_WriteStatusHeartbeat("emergency_stop", "FLAT");
      return;
   }
   if(TrailingEnabled && Risk_DemoTradingAllowed())
      Risk_TrailOpen(MagicNumber, TrailingATR_Mult);
   bool spread_blocked = Filters_SpreadTooWide(_Symbol, MaxSpreadPoints);
   string mode = Exness_IsAgentMode() ? "agent" : (Exness_IsPriceMoveMode() ? "price_move" : "idle");
   Exness_WriteStatusHeartbeat(spread_blocked ? "blocked_spread" : "running",
                               spread_blocked ? "FLAT" : mode);
}

void Exness_AppendDealCsv(ulong deal)
{
   if(deal == 0) return;
   if(HistoryDealGetInteger(deal, DEAL_MAGIC) != MagicNumber) return;
   long entry = HistoryDealGetInteger(deal, DEAL_ENTRY);
   if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_OUT_BY)
      return;
   double profit = HistoryDealGetDouble(deal, DEAL_PROFIT)
                 + HistoryDealGetDouble(deal, DEAL_SWAP)
                 + HistoryDealGetDouble(deal, DEAL_COMMISSION);
   string result = (profit > 0) ? "win" : ((profit < 0) ? "loss" : "flat");
   string side = (HistoryDealGetInteger(deal, DEAL_TYPE) == DEAL_TYPE_BUY) ? "BUY" : "SELL";
   string sym = HistoryDealGetString(deal, DEAL_SYMBOL);
   double vol = HistoryDealGetDouble(deal, DEAL_VOLUME);
   string ts_str = TimeToString(TimeGMT(), TIME_DATE|TIME_SECONDS);
   for(int pass = 0; pass < 2; pass++)
   {
      int flags = FILE_READ|FILE_WRITE|FILE_CSV|FILE_ANSI | ((pass == 1) ? FILE_COMMON : 0);
      bool write_header = !FileIsExist("raflay_exness_deals.csv", (pass == 1) ? FILE_COMMON : 0);
      int h = FileOpen("raflay_exness_deals.csv", flags, ',');
      if(h == INVALID_HANDLE)
         continue;
      FileSeek(h, 0, SEEK_END);
      if(write_header)
         FileWrite(h, "deal_id", "symbol", "direction", "volume", "pnl", "result", "ts");
      FileWrite(h, IntegerToString(deal), sym, side, DoubleToString(vol, 2),
                DoubleToString(profit, 2), result, ts_str);
      FileClose(h);
   }
}

void OnTradeTransaction(const MqlTradeTransaction& trans,
                        const MqlTradeRequest& request,
                        const MqlTradeResult& result)
{
   // Refresh consecutive-loss GV when our deals close
   if(trans.type == TRADE_TRANSACTION_DEAL_ADD)
   {
      Risk_UpdateConsecLosses(MagicNumber);
      Exness_AppendDealCsv(trans.deal);
   }
}
