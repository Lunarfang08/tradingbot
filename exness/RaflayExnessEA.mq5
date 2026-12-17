//+------------------------------------------------------------------+
//| RaflayExnessEA.mq5                                               |
//| Exness / MT5 EA — price_move demo (Quotex/Binance) + RSI signal  |
//+------------------------------------------------------------------+
#property copyright "RAFLAY / DELOVINA"
#property version   "1.15"
#property strict

#include "Indicators.mqh"
#include "Risk.mqh"
#include "Filters.mqh"
#include "Notify.mqh"

input long   MagicNumber           = 26042201;
input string SymbolList            = "EURUSD,GBPUSD,USDJPY";
// price_move mirrors agents.yaml price_move_demo (NO force/timer entries)
input string EntryMode             = "price_move";
input int    LookbackSeconds       = 20;
input double MinMoveBps            = 0.15;   // Quotex OTC-like for Sunday demo volume
input int    EntryCooldownSeconds  = 3;
input ENUM_TIMEFRAMES TradeTF      = PERIOD_M1;  // ATR TF only — entries are tick/price_move
input int    RiskPercentX100       = 100;   // 1.00%  (value / 100)
input double SL_ATR_Mult           = 1.0;
input double TP_RR                 = 1.0;   // faster turnover for demo fills
input bool   TrailingEnabled       = false;
input double TrailingATR_Mult      = 1.0;
input int    TrailingTimerSeconds  = 15;    // heartbeat / trail only — never places entries
input int    MaxSpreadPoints       = 500;   // weekend/crypto spreads must not block demo
input bool   NewsFilterEnabled     = false;
input int    NewsPauseMinutes      = 30;
input string NewsCalendarFile      = "news_calendar.csv";
input string NewsCurrencies        = "USD,EUR,GBP";
input bool   SessionFilterEnabled  = false;
input int    SessionStartHour      = 7;
input int    SessionEndHour        = 21;
input int    MaxOpenTrades         = 3;
input double MinProfitProbabilityPercent = 0.0;  // same as Quotex/Binance demo (0 = do not block)
input double DailyLossPercent      = 5.0;
input double MaxDrawdownPercent    = 15.0;
input int    MaxConsecutiveLosses  = 5;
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
input bool   BollingerFilter       = false;
input int    BB_Period             = 20;
input double BB_Std                = 2.0;

datetime g_last_bar_time = 0;
datetime g_last_status_write = 0;
datetime g_last_entry_time = 0;
datetime g_last_move_eval = 0;

#define PM_MAX_SAMPLES 320
datetime g_pm_ts[];
double   g_pm_px[];
int      g_pm_count = 0;

void Exness_WriteStatusHeartbeat(const string state, const string last_signal)
{
   // Python bridge copies MQL5/Files/raflay_exness_status.json → logs/runtime/exness.json
   int h = FileOpen("raflay_exness_status.json", FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE)
      return;
   string demo = (AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO) ? "true" : "false";
   string emergency = Risk_EmergencyStopActive() ? "true" : "false";
   bool spread_blocked = (state == "blocked_spread");
   string alert = spread_blocked ? "spread too wide" : "";
   int opens = Risk_CountOpen(MagicNumber);
   string json = StringFormat(
      "{\"platform\":\"exness\",\"state\":\"%s\",\"updated_at\":\"%s\",\"demo\":%s,"
      "\"emergency_stop\":%s,\"open_count\":%d,\"symbol\":\"%s\",\"magic\":%d,"
      "\"connected\":%s,\"entry_mode\":\"%s\",\"last_signal\":{\"asset\":\"%s\",\"side\":\"%s\"},"
      "\"healthy\":%s,\"alerts\":[\"%s\"]}",
      state,
      TimeToString(TimeGMT(), TIME_DATE|TIME_SECONDS),
      demo,
      emergency,
      opens,
      _Symbol,
      MagicNumber,
      TerminalInfoInteger(TERMINAL_CONNECTED) ? "true" : "false",
      EntryMode,
      _Symbol,
      last_signal,
      (StringCompare(demo, "true") == 0 && StringCompare(emergency, "false") == 0 && !spread_blocked) ? "true" : "false",
      alert
   );
   FileWriteString(h, json);
   FileClose(h);
}

bool Exness_IsPriceMoveMode()
{
   string m = EntryMode;
   StringToLower(m);
   return (m == "price_move" || m == "pricemove" || m == "move");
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
   double thr = MathMax(0.05, MinMoveBps);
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
   double lot = Risk_LotFromPercent(RiskPercentX100 / 10000.0, sl_dist);
   if(lot <= 0)
   {
      lot = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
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
   Print("RaflayExnessEA 1.15 demo init ", _Symbol, " mode=", EntryMode,
         " MinMoveBps=", MinMoveBps, " lookback=", LookbackSeconds,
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

   if(Exness_IsPriceMoveMode())
   {
      double mid = Exness_MidPrice();
      Exness_PriceMoveObserve(mid);
      // Same cadence as Quotex/Binance poll — evaluate on price ticks, not a trade timer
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
            Print("Exness waiting move=", DoubleToString(move, 3), "bps need>=", MinMoveBps);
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

   // Classic closed-bar RSI/EMA path (STRATEGY.md)
   datetime bar_time = iTime(_Symbol, TradeTF, 0);
   if(bar_time == g_last_bar_time)
      return;
   g_last_bar_time = bar_time;

   int signal = Indicators_Signal(TradeTF, RSI_Period, EMA_Fast, EMA_Slow, BollingerFilter, BB_Period, BB_Std);
   if(signal == 0)
      return;
   Exness_TryEntry(signal, "signal_bar");
}

void OnTimer()
{
   Risk_UpdateConsecLosses(MagicNumber);
   if(Risk_EmergencyStopActive())
   {
      Risk_CloseAllMagic(MagicNumber);
      Exness_WriteStatusHeartbeat("emergency_stop", "FLAT");
      return;
   }
   if(TrailingEnabled && Risk_DemoTradingAllowed())
      Risk_TrailOpen(MagicNumber, TrailingATR_Mult);
   bool spread_blocked = Filters_SpreadTooWide(_Symbol, MaxSpreadPoints);
   Exness_WriteStatusHeartbeat(spread_blocked ? "blocked_spread" : "running",
                               spread_blocked ? "FLAT" : (Exness_IsPriceMoveMode() ? "price_move" : "scan"));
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
   bool write_header = !FileIsExist("raflay_exness_deals.csv");
   int h = FileOpen("raflay_exness_deals.csv", FILE_READ|FILE_WRITE|FILE_CSV|FILE_ANSI, ',');
   if(h == INVALID_HANDLE)
      return;
   FileSeek(h, 0, SEEK_END);
   if(write_header)
      FileWrite(h, "deal_id", "symbol", "direction", "volume", "pnl", "result", "ts");
   FileWrite(h, IntegerToString(deal), sym, side, DoubleToString(vol, 2),
             DoubleToString(profit, 2), result, TimeToString(TimeGMT(), TIME_DATE|TIME_SECONDS));
   FileClose(h);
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
