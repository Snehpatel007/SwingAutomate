import yfinance as yf
import numpy as np

ticker = yf.Ticker("THANGAMAYL.NS")
hist = ticker.history(period="300d")
print(f"Rows: {len(hist)}")
print(f"Last 3 closes: {hist['Close'].values[-3:]}")
print(f"Last 3 highs: {hist['High'].values[-3:]}")
print(f"Any NaN: {np.isnan(hist['Close'].values).any()}")