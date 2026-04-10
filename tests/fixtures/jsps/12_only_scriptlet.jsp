<%
// Pure server-side logic, no markup
String result = computeResult();
session.setAttribute("result", result);
response.sendRedirect("done.jsp");
%>
