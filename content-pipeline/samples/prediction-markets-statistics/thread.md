1/14 Your win rate on prediction markets says almost nothing about your skill. Here is how to measure edge properly, straight from a sharp guide on using statistics to trade.

---

2/14 Trade only when the edge is larger than the fee plus half the spread plus your model error. If it is not, skip the trade.

---

3/14 Say a wallet won 7 of its last 10 trades. Do not call it a 70% trader. Start from a prior of Beta(2, 2), which acts like 4 imaginary trades split evenly. After 7 wins and 3 losses you get Beta(9, 5), with a mean of 9 / 14 = 64.3%. (illustrative example from the source)

---

4/14 This is called shrinkage, and it protects you from lucky streaks. (illustrative example from the source)

---

5/14 Log every forecast before you trade. Once a month, compute Brier and draw the calibration diagram. It shows overconfidence long before your profit does.

---

6/14 One of the oldest findings in betting markets is that cheap outcomes tend to be overpriced and expensive ones underpriced.

---

7/14 Studies of horse racing found this pattern, and research on prediction markets reports it too, often stronger on markets that resolve far in the future.

---

8/14 One prediction market trade has a standard deviation of about 0.45. For a one-sided test at p below 0.01 (z = 2.33), the trades needed are n = (2.33 x 0.45 / edge) squared. An average edge of 1 cent needs about 11,000 trades, 5 cents about 440, and 10 cents about 110.

---

9/14 In a simulation of 1,000 strategies with zero true edge, each tested on one year of daily data, the best one shows an annual Sharpe of about 3.2. Most people would call that a discovery. (illustrative example from the source)

---

10/14 Closing line value compares the price you paid with the price shortly before the market resolves. Example: 200 trades, average CLV +2.1 cents, standard deviation 6 cents, gives t of about 4.9. (illustrative example from the source)

---

11/14 The same 2.1 cents measured on outcomes, where one trade has a standard deviation near 45 cents, gives t of only about 0.7. (illustrative example from the source)

---

12/14 Full Kelly has the biggest median, yet in 1 of 20 runs it ends with a third of the start, and a drop of 83% is normal on the way. Half Kelly gives about 75% of the growth with much smaller swings. Twice Kelly loses. (illustrative example from the source)

---

13/14 All of this comes from "How to Use Statistics to Win on Prediction Markets" by @jasperbellx. Go read the original and follow them.

---

14/14 Their caveat: All examples use illustrative numbers or simulations, not market data. Not financial advice.

<!-- provenance (not part of the post)
note: prediction-markets-statistics; folder: The Prediction Markets
- pm-rule-edge [03 Edge and expected value] from HZgEtaQWkAA1NHv.jpeg
- pm-shrinkage [04 Start from a base rate] from HZgEtaQWkAA1NHv.jpeg
- pm-rule-brier [05 Grade your forecasts] from HZgEtaPWQAAeV_D.jpeg
- pm-longshot [06 Favorite and longshot bias] from HZgEtaPWQAAeV_D.jpeg
- pm-trades-needed [07 How many trades you need] from HZgEtaTXUAAX0lY.jpeg
- pm-many-tests [08 Many tests fool you] from HZgEtaTXUAAX0lY.jpeg
- pm-clv [09 Closing line value] from HZgEtbBX0AIY_bU.jpeg
- pm-fractional-kelly [12 Why use a fraction of Kelly] from HZgEtatXcAA1Hvp.jpeg
-->
