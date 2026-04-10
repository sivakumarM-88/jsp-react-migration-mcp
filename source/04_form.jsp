<%@ page contentType="text/html;charset=UTF-8" %>
<html>
<body>
  <form action="/transfer/submit" method="POST">
    <label>From: <input type="text" name="fromAccount" required="required" /></label>
    <label>To: <input type="text" name="toAccount" required="required" /></label>
    <label>Amount: <input type="number" name="amount" min="0" step="0.01" /></label>
    <select name="currency">
      <option value="USD">USD</option>
      <option value="EUR">EUR</option>
    </select>
    <textarea name="memo" rows="3" cols="40"></textarea>
    <button type="submit">Transfer</button>
  </form>
</body>
</html>
