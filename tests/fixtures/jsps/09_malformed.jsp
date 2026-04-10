<%@ page contentType="text/html" %>
<html>
<body>
  <h1>Unclosed heading
  <p>Mismatched <span>tags</p></span>
  <% if (true) { %>
    <div>conditional
  <%-- missing close on this comment
  <p>Still readable in recovery mode</p>
</body>
</html>
