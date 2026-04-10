<%@ page import="java.util.*" %>
<%! private int counter = 0; %>
<%
  String userName = (String) request.getAttribute("userName");
  if (userName == null) { userName = "Guest"; }
  counter++;
%>
<html>
<body>
  <h1>Welcome, <%= userName %>!</h1>
  <p>Visit count: <%= counter %></p>
</body>
</html>
