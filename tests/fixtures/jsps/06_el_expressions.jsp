<%@ page contentType="text/html;charset=UTF-8" %>
<html>
<body>
  <h1>${pageTitle}</h1>
  <p>User: ${user.firstName} ${user.lastName}</p>
  <p>Items: ${empty cart.items ? 'cart is empty' : cart.items.size()}</p>
  <a href="/profile/${user.id}">Profile</a>
</body>
</html>
