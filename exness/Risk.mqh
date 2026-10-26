//+------------------------------------------------------------------+
//| Risk.mqh                                                           |
//+------------------------------------------------------------------+
#ifndef RAFLAY_RISK_MQH
#define RAFLAY_RISK_MQH

int Risk_CountOpen(long magic)
{
   int count = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) == magic && PositionGetString(POSITION_SYMBOL) == _Symbol)
         count++;
   }
   return count;
}

bool Risk_AllowNewTrade(long magic, int max_open, double daily_loss_pct, double max_dd_pct, int max_consec)
{
   if(Risk_CountOpen(magic) >= max_open)
      return false;
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   if(balance <= 0) return false;
   double dd = (balance - equity) / balance * 100.0;
   if(dd >= max_dd_pct)
      return false;
   // Daily loss approximated vs day-start balance is simplified here:
   static double day_start_equity = 0;
   static int day = -1;
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   if(day != dt.day)
   {
      day = dt.day;
      day_start_equity = equity;
   }
   if(day_start_equity > 0)
   {
      double day_loss = (day_start_equity - equity) / day_start_equity * 100.0;
      if(day_loss >= daily_loss_pct)
         return false;
   }
   // Consecutive losses tracked via global variable
   double consec = GlobalVariableGet("RaflayConsecLoss");
   if(consec >= max_consec)
      return false;
   return true;
}

double Risk_LotFromPercent(double risk_pct, double sl_distance)
{
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double risk_money = equity * risk_pct;
   double tick_value = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE);
   double tick_size  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(tick_size <= 0 || sl_distance <= 0 || tick_value <= 0)
      return 0;
   double loss_per_lot = (sl_distance / tick_size) * tick_value;
   if(loss_per_lot <= 0) return 0;
   double lot = risk_money / loss_per_lot;
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   lot = MathFloor(lot / step) * step;
   if(lot < vmin) lot = vmin;
   if(lot > vmax) lot = vmax;
   return lot;
}

void Risk_CloseOpposite(long magic, int signal)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != magic) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      long type = PositionGetInteger(POSITION_TYPE);
      bool close = (signal > 0 && type == POSITION_TYPE_SELL) || (signal < 0 && type == POSITION_TYPE_BUY);
      if(!close) continue;
      MqlTradeRequest req; MqlTradeResult res; ZeroMemory(req); ZeroMemory(res);
      req.action = TRADE_ACTION_DEAL;
      req.position = ticket;
      req.symbol = _Symbol;
      req.volume = PositionGetDouble(POSITION_VOLUME);
      req.type = (type == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      req.price = (type == POSITION_TYPE_BUY) ? SymbolInfoDouble(_Symbol, SYMBOL_BID)
                                              : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
      req.magic = magic;
      OrderSend(req, res);
   }
}

void Risk_UpdateConsecLosses(long magic)
{
   // Count most recent closed deals for this magic; update RaflayConsecLoss GV.
   // Uses history of today.
   datetime from = TimeCurrent() - 7 * 24 * 3600;
   if(!HistorySelect(from, TimeCurrent()))
      return;
   int consec = 0;
   int total = HistoryDealsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0) continue;
      if(HistoryDealGetInteger(ticket, DEAL_MAGIC) != magic) continue;
      long entry = HistoryDealGetInteger(ticket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_OUT_BY)
         continue;
      double profit = HistoryDealGetDouble(ticket, DEAL_PROFIT)
                    + HistoryDealGetDouble(ticket, DEAL_SWAP)
                    + HistoryDealGetDouble(ticket, DEAL_COMMISSION);
      if(profit < 0)
         consec++;
      else if(profit > 0)
         break;
   }
   GlobalVariableSet("RaflayConsecLoss", (double)consec);
}

void Risk_TrailOpen(long magic, double atr_mult)
{
   double atr = 0;
   int h = iATR(_Symbol, PERIOD_M15, 14);
   double buf[];
   if(h != INVALID_HANDLE && CopyBuffer(h, 0, 0, 1, buf) > 0)
      atr = buf[0] * atr_mult;
   if(atr <= 0) return;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != magic) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      long type = PositionGetInteger(POSITION_TYPE);
      double price = PositionGetDouble(POSITION_PRICE_OPEN);
      double sl = PositionGetDouble(POSITION_SL);
      double new_sl = sl;
      if(type == POSITION_TYPE_BUY)
      {
         double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
         new_sl = MathMax(sl, bid - atr);
      }
      else
      {
         double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
         new_sl = (sl == 0) ? ask + atr : MathMin(sl, ask + atr);
      }
      if(new_sl == sl) continue;
      MqlTradeRequest req; MqlTradeResult res; ZeroMemory(req); ZeroMemory(res);
      req.action = TRADE_ACTION_SLTP;
      req.position = ticket;
      req.symbol = _Symbol;
      req.sl = new_sl;
      req.tp = PositionGetDouble(POSITION_TP);
      OrderSend(req, res);
   }
}

#endif
