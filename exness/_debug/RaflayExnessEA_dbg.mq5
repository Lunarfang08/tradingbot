//+------------------------------------------------------------------+
//| RaflayExnessEA.mq5                                               |
//| Exness / MT5 EA — RSI + EMA strategy (mirrors docs/STRATEGY.md)  |
//+------------------------------------------------------------------+
#property copyright "RAFLAY / DELOVINA"
#property version   "1.10"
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
   Print("RaflayExnessEA init Magic=", MagicNumber);
   if(TelegramEnabled)
      Notify_Configure(TelegramBotToken, TelegramChatId);
   // Trailing / consec-loss bookkeeping timer
   int timer_s = MathMax(5, TrailingTimerSeconds);
   if(!EventSetTimer(timer_s))
      Print("EventSetTimer failed err=", GetLastError());
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("RaflayExnessEA deinit reason=", reason);
   Print("DBG2 calls=",g_n_calls," copyfail=",g_n_copyfail," rsi_bull=",g_n_rsi_bull," rsi_bear=",g_n_rsi_bear," ema_bull=",g_n_ema_bull," ema_bear=",g_n_ema_bear," bb_bull=",g_n_bb_bull," bb_bear=",g_n_bb_bear);
   Print("DBG bars=",g_c_bars," session_block=",g_c_session," spread_block=",g_c_spread," news_block=",g_c_news," risk_block=",g_c_risk," no_signal=",g_c_nosig," buy=",g_c_buy," sell=",g_c_sell," lot0=",g_c_lot0," sent=",g_c_sent);
}

int g_c_bars=0,g_c_session=0,g_c_spread=0,g_c_news=0,g_c_risk=0,g_c_nosig=0,g_c_buy=0,g_c_sell=0,g_c_lot0=0,g_c_sent=0;

void OnTick()
{
   datetime bar_time = iTime(_Symbol, PERIOD_M15, 0);
   if(bar_time == g_last_bar_time)
      return;
   g_last_bar_time = bar_time;
   g_c_bars++;
   if(SessionFilterEnabled && !Filters_InSession(SessionStartHour, SessionEndHour)) { g_c_session++; return; }
   if(Filters_SpreadTooWide(_Symbol, MaxSpreadPoints)) { g_c_spread++; return; }
   if(NewsFilterEnabled && Filters_NewsPause(NewsPauseMinutes, NewsCalendarFile, NewsCurrencies)) { g_c_news++; return; }
   if(!Risk_AllowNewTrade(MagicNumber, MaxOpenTrades, DailyLossPercent, MaxDrawdownPercent, MaxConsecutiveLosses)) { g_c_risk++; return; }
   int signal = Indicators_Signal(PERIOD_M15, RSI_Period, EMA_Fast, EMA_Slow, BollingerFilter, BB_Period, BB_Std);
   if(signal == 0) { g_c_nosig++; return; }
   if(signal > 0) g_c_buy++; else g_c_sell++;
   if(CloseOnOpposite)
      Risk_CloseOpposite(MagicNumber, signal);
   double atr = Indicators_ATR(PERIOD_M15, 14, 1);
   double point = SymbolInfoDouble(_Symbol, SYMBOL_POINT);
   double sl_dist = MathMax(atr * SL_ATR_Mult, 30 * point);
   double tp_dist = sl_dist * TP_RR;
   double lot = Risk_LotFromPercent(RiskPercentX100 / 100.0, sl_dist);
   if(lot <= 0) { g_c_lot0++; Print("DBG lot<=0 sl_dist=", sl_dist, " atr=", atr); return; }
   double price = (signal > 0) ? SymbolInfoDouble(_Symbol, SYMBOL_ASK) : SymbolInfoDouble(_Symbol, SYMBOL_BID);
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
   req.sl       = sl;
   req.tp       = tp;
   req.deviation = 20;
   req.magic    = MagicNumber;
   req.comment  = "RaflayExnessEA";
   if(!OrderSend(req, res)) { Print("DBG OrderSend failed ", GetLastError()); return; }
   g_c_sent++;
}

void OnTimer()
{
   Risk_UpdateConsecLosses(MagicNumber);
   if(TrailingEnabled)
      Risk_TrailOpen(MagicNumber, TrailingATR_Mult);
}

void OnTradeTransaction(const MqlTradeTransaction& trans,
                        const MqlTradeRequest& request,
                        const MqlTradeResult& result)
{
   // Refresh consecutive-loss GV when our deals close
   if(trans.type == TRADE_TRANSACTION_DEAL_ADD)
      Risk_UpdateConsecLosses(MagicNumber);
}
