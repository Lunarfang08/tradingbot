//+------------------------------------------------------------------+
//| Indicators.mqh — RSI / EMA / Bollinger signal                    |
//| Mirrors shared/signals.py (the rules the Binance bot uses):      |
//|   RSI cross or soft recovery within the last 12 closed bars      |
//|   AND EMA fast vs slow on the last closed bar                    |
//|   AND (if enabled) price touched the Bollinger band within 12 bars|
//+------------------------------------------------------------------+
#ifndef RAFLAY_INDICATORS_MQH
#define RAFLAY_INDICATORS_MQH

#define RSI_OVERSOLD    30.0
#define RSI_OVERBOUGHT  70.0
#define RSI_LOOKBACK    12   // bars, matches rsi_lookback_bars in config/quotex.yaml
#define BB_LOOKBACK     12   // bars, matches bollinger_lookback_bars

double Indicators_ATR(ENUM_TIMEFRAMES tf, int period, int shift)
{
   int handle = iATR(_Symbol, tf, period);
   if(handle == INVALID_HANDLE)
      return 0;
   double buf[];
   if(CopyBuffer(handle, 0, shift, 1, buf) <= 0)
      return 0;
   return buf[0];
}

int Indicators_Signal(ENUM_TIMEFRAMES tf, int rsi_period, int ema_fast, int ema_slow,
                      bool use_bb, int bb_period, double bb_std)
{
   int h_rsi  = iRSI(_Symbol, tf, rsi_period, PRICE_CLOSE);
   int h_fast = iMA(_Symbol, tf, ema_fast, 0, MODE_EMA, PRICE_CLOSE);
   int h_slow = iMA(_Symbol, tf, ema_slow, 0, MODE_EMA, PRICE_CLOSE);
   int h_bb   = iBands(_Symbol, tf, bb_period, 0, bb_std, PRICE_CLOSE);
   if(h_rsi == INVALID_HANDLE || h_fast == INVALID_HANDLE || h_slow == INVALID_HANDLE || h_bb == INVALID_HANDLE)
      return 0;

   // RSI for the last RSI_LOOKBACK+1 closed bars.
   // Non-series array: rsi[0] = shift RSI_LOOKBACK+1 (oldest), rsi[RSI_LOOKBACK] = shift 1 (latest closed bar).
   // RSI at bar shift s is therefore rsi[RSI_LOOKBACK + 1 - s].
   double rsi[];
   ArrayResize(rsi, RSI_LOOKBACK + 1);
   if(CopyBuffer(h_rsi, 0, 1, RSI_LOOKBACK + 1, rsi) < RSI_LOOKBACK + 1) return 0;

   bool rsi_bull_recent = false;
   bool rsi_bear_recent = false;
   for(int s = 1; s <= RSI_LOOKBACK; s++)
   {
      double cur  = rsi[RSI_LOOKBACK + 1 - s];
      double prev = rsi[RSI_LOOKBACK + 1 - (s + 1)];
      bool crossed_up   = (prev <= RSI_OVERSOLD && cur > RSI_OVERSOLD);
      bool rising_soft  = (cur < RSI_OVERSOLD + 5 && cur > prev);
      bool crossed_down = (prev >= RSI_OVERBOUGHT && cur < RSI_OVERBOUGHT);
      bool falling_soft = (cur > RSI_OVERBOUGHT - 5 && cur < prev);
      if(crossed_up || rising_soft) rsi_bull_recent = true;
      if(crossed_down || falling_soft) rsi_bear_recent = true;
   }

   // EMA trend on the last closed bar (shift 1)
   double f1[1], s1[1];
   if(CopyBuffer(h_fast, 0, 1, 1, f1) < 1) return 0;
   if(CopyBuffer(h_slow, 0, 1, 1, s1) < 1) return 0;
   bool ema_bull = f1[0] > s1[0];
   bool ema_bear = f1[0] < s1[0];

   // Bollinger touch within the last BB_LOOKBACK closed bars (shifts 1..12).
   // All arrays use the same start and count, so index k refers to the same bar in each.
   bool bb_bull = true;
   bool bb_bear = true;
   if(use_bb && h_bb != INVALID_HANDLE)
   {
      double lower[], upper[], close[], low[], high[];
      if(CopyBuffer(h_bb, 2, 1, BB_LOOKBACK, lower) < BB_LOOKBACK) return 0;
      if(CopyBuffer(h_bb, 1, 1, BB_LOOKBACK, upper) < BB_LOOKBACK) return 0;
      if(CopyClose(_Symbol, tf, 1, BB_LOOKBACK, close) < BB_LOOKBACK) return 0;
      if(CopyLow(_Symbol, tf, 1, BB_LOOKBACK, low) < BB_LOOKBACK) return 0;
      if(CopyHigh(_Symbol, tf, 1, BB_LOOKBACK, high) < BB_LOOKBACK) return 0;
      bb_bull = false;
      bb_bear = false;
      for(int k = 0; k < BB_LOOKBACK; k++)
      {
         if(low[k] <= lower[k] || close[k] <= lower[k]) bb_bull = true;
         if(high[k] >= upper[k] || close[k] >= upper[k]) bb_bear = true;
      }
   }

   bool bull = rsi_bull_recent && ema_bull && bb_bull;
   bool bear = rsi_bear_recent && ema_bear && bb_bear;
   if(bull && bear) return 0;   // conflicting signals: stay flat, as in shared/signals.py
   if(bull) return 1;
   if(bear) return -1;
   return 0;
}

#endif
