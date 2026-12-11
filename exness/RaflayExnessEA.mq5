//+------------------------------------------------------------------+
//| RaflayExnessEA.mq5                                               |
//| Exness / MT5 EA — RSI + EMA strategy (mirrors docs/STRATEGY.md)  |
//+------------------------------------------------------------------+
#property copyright "RAFLAY / DELOVINA"
#property version   "1.13"
#property strict

#include "Indicators.mqh"
#include "Risk.mqh"
#include "Filters.mqh"
#include "Notify.mqh"

input long   MagicNumber           = 26042201;
input string SymbolList            = "EURUSD,GBPUSD,USDJPY";
input int    RiskPercentX100       = 100;   // 1.00%  (value / 100)
input double SL_ATR_Mult           = 1.5;
input double TP_RR                 = 2.0;
input bool   TrailingEnabled       = false;
input double TrailingATR_Mult      = 1.0;
input int    TrailingTimerSeconds  = 30;
input int    MaxSpreadPoints       = 25;
input bool   NewsFilterEnabled     = true;
input int    NewsPauseMinutes      = 30;
input string NewsCalendarFile      = "news_calendar.csv";
input string NewsCurrencies        = "USD,EUR,GBP";
input bool   SessionFilterEnabled  = true;
input int    SessionStartHour      = 7;
input int    SessionEndHour        = 21;
input int    MaxOpenTrades         = 3;
input double MinProfitProbabilityPercent = 75.0;
input double DailyLossPercent      = 5.0;
input double MaxDrawdownPercent    = 15.0;
input int    MaxConsecutiveLosses  = 5;
input bool   CloseOnOpposite       = true;
// STRATEGY.md: hedging / grid / martingale stay OFF — Init refuses if enabled
input bool   HedgingEnabled        = false;
input bool   GridEnabled           = false;
input bool   MartingaleEnabled     = false;
input bool   TelegramEnabled       = true;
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

void Exness_WriteStatusHeartbeat(const string state, const string last_signal)
{
   // Python bridge copies MQL5/Files/raflay_exness_status.json → logs/runtime/exness.json
   int h = FileOpen("raflay_exness_status.json", FILE_WRITE|FILE_TXT|FILE_ANSI);
   if(h == INVALID_HANDLE)
      return;
   string demo = (AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO) ? "true" : "false";
   string emergency = Risk_EmergencyStopActive() ? "true" : "false";
   int opens = Risk_CountOpen(MagicNumber);
   string json = StringFormat(
      "{\"platform\":\"exness\",\"state\":\"%s\",\"updated_at\":\"%s\",\"demo\":%s,"
      "\"emergency_stop\":%s,\"open_count\":%d,\"symbol\":\"%s\",\"magic\":%d,"
      "\"connected\":%s,\"last_signal\":{\"asset\":\"%s\",\"side\":\"%s\"},"
      "\"healthy\":%s}",
      state,
      TimeToString(TimeGMT(), TIME_DATE|TIME_SECONDS),
      demo,
      emergency,
      opens,
      _Symbol,
      MagicNumber,
      TerminalInfoInteger(TERMINAL_CONNECTED) ? "true" : "false",
      _Symbol,
      last_signal,
      (StringCompare(demo, "true") == 0 && StringCompare(emergency, "false") == 0) ? "true" : "false"
   );
   FileWriteString(h, json);
   FileClose(h);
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
   Print("RaflayExnessEA 1.13 demo init ", _Symbol, " M15 Magic=", MagicNumber,
         " connected=", TerminalInfoInteger(TERMINAL_CONNECTED));
   if(TelegramEnabled)
      Notify_Configure(TelegramBotToken, TelegramChatId);
   // Trailing / consec-loss / emergency / status heartbeat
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
      return;
   datetime bar_time = iTime(_Symbol, PERIOD_M15, 0);
   if(bar_time == g_last_bar_time)
      return; // new bar only
   // Work on closed bar (index 1)
   g_last_bar_time = bar_time;

   if(SessionFilterEnabled && !Filters_InSession(SessionStartHour, SessionEndHour))
      return;
   if(Filters_SpreadTooWide(_Symbol, MaxSpreadPoints))
      return;
   if(NewsFilterEnabled && Filters_NewsPause(NewsPauseMinutes, NewsCalendarFile, NewsCurrencies))
      return;
   int signal = Indicators_Signal(PERIOD_M15, RSI_Period, EMA_Fast, EMA_Slow, BollingerFilter, BB_Period, BB_Std);
   // 1 = buy, -1 = sell, 0 = flat
   if(signal == 0)
      return;

   if(CloseOnOpposite)
      Risk_CloseOpposite(MagicNumber, signal);
   // A netting order would change the existing position, including its protective stops.
   if(AccountInfoInteger(ACCOUNT_MARGIN_MODE) != ACCOUNT_MARGIN_MODE_RETAIL_HEDGING
      && PositionSelect(_Symbol))
      return;
   if(!Risk_AllowNewTrade(MagicNumber, MaxOpenTrades, DailyLossPercent, MaxDrawdownPercent, MaxConsecutiveLosses))
      return;
   if(MinProfitProbabilityPercent > 0 && !Risk_ProfitSupported(MagicNumber, signal, MinProfitProbabilityPercent))
      return;

   double atr = Indicators_ATR(PERIOD_M15, 14, 1);
   MqlTick tick;
   if(atr <= 0 || !SymbolInfoTick(_Symbol, tick) || tick.bid <= 0 || tick.ask < tick.bid)
      return;
   double point = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   double stop_level = SymbolInfoInteger(_Symbol, SYMBOL_TRADE_STOPS_LEVEL) * point;
   double sl_dist = MathMax(MathMax(atr * SL_ATR_Mult, 30 * point), stop_level + tick.ask - tick.bid + point);
   double tp_dist = sl_dist * TP_RR;
   // RiskPercentX100 = 100 means 1.00% of equity; Risk_LotFromPercent takes a fraction (0.01)
   double lot = Risk_LotFromPercent(RiskPercentX100 / 10000.0, sl_dist);
   if(lot <= 0)
      return;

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
   req.comment  = "RaflayExnessEA";
   if(!Risk_SendMarket(req, res))
      return;
   Print("Exness demo ENTRY ", _Symbol, " deal=", res.deal, " volume=", res.volume,
         " price=", res.price, " SL=", req.sl, " TP=", req.tp);
   if(TelegramEnabled)
      Notify_Send(StringFormat("Exness ENTRY %s %s lot=%.2f SL=%.5f TP=%.5f",
                               _Symbol, (signal > 0 ? "BUY" : "SELL"), res.volume, req.sl, req.tp));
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
   Exness_WriteStatusHeartbeat("running", "scan");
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
