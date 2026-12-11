//+------------------------------------------------------------------+
//| Indicators.mqh — RSI / EMA / Bollinger helpers                     |
//+------------------------------------------------------------------+
#ifndef RAFLAY_INDICATORS_MQH
#define RAFLAY_INDICATORS_MQH
int g_n_rsi_bull=0,g_n_rsi_bear=0,g_n_ema_bull=0,g_n_ema_bear=0,g_n_bb_bull=0,g_n_bb_bear=0,g_n_calls=0,g_n_copyfail=0;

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
   int h_rsi = iRSI(_Symbol, tf, rsi_period, PRICE_CLOSE);
   int h_fast = iMA(_Symbol, tf, ema_fast, 0, MODE_EMA, PRICE_CLOSE);
   int h_slow = iMA(_Symbol, tf, ema_slow, 0, MODE_EMA, PRICE_CLOSE);
   int h_bb = iBands(_Symbol, tf, bb_period, 0, bb_std, PRICE_CLOSE);
   if(h_rsi == INVALID_HANDLE || h_fast == INVALID_HANDLE || h_slow == INVALID_HANDLE)
      return 0;

   double rsi[3], fast[3], slow[3], lower[3], upper[3], close[3], low[3], high[3];
   if(CopyBuffer(h_rsi, 0, 1, 3, rsi) < 3) { g_n_copyfail++; return 0; }
   if(CopyBuffer(h_fast, 0, 1, 3, fast) < 3) return 0;
   if(CopyBuffer(h_slow, 0, 1, 3, slow) < 3) return 0;
   if(CopyClose(_Symbol, tf, 1, 3, close) < 3) return 0;
   if(CopyLow(_Symbol, tf, 1, 3, low) < 3) return 0;
   if(CopyHigh(_Symbol, tf, 1, 3, high) < 3) return 0;

   bool bb_ok_bull = true;
   bool bb_ok_bear = true;
   if(use_bb && h_bb != INVALID_HANDLE)
   {
      if(CopyBuffer(h_bb, 2, 1, 3, lower) < 3) return 0; // lower
      if(CopyBuffer(h_bb, 1, 1, 3, upper) < 3) return 0; // upper
      bb_ok_bull = false;
      bb_ok_bear = false;
      for(int i = 0; i < 3; i++)
      {
         if(low[i] <= lower[i] || close[i] <= lower[i]) bb_ok_bull = true;
         if(high[i] >= upper[i] || close[i] >= upper[i]) bb_ok_bear = true;
      }
   }

   // Arrays from CopyBuffer are series=false here (index 0 = oldest of the 3)
   double prev_rsi = rsi[1];
   double cur_rsi  = rsi[2];
   bool rsi_bull = (prev_rsi <= 30 && cur_rsi > 30) || (cur_rsi < 35 && cur_rsi > prev_rsi);
   bool rsi_bear = (prev_rsi >= 70 && cur_rsi < 70) || (cur_rsi > 65 && cur_rsi < prev_rsi);
   bool ema_bull = fast[2] > slow[2];
   bool ema_bear = fast[2] < slow[2];
   g_n_calls++; if(rsi_bull) g_n_rsi_bull++; if(rsi_bear) g_n_rsi_bear++; if(ema_bull) g_n_ema_bull++; if(ema_bear) g_n_ema_bear++; if(bb_ok_bull) g_n_bb_bull++; if(bb_ok_bear) g_n_bb_bear++;

   if(rsi_bull && ema_bull && bb_ok_bull) return 1;
   if(rsi_bear && ema_bear && bb_ok_bear) return -1;
   return 0;
}

#endif
