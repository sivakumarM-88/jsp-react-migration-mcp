<%@ taglib prefix="s" uri="/struts-tags" %>
<html>
<body>
  <s:form action="login" method="post">
    <s:textfield name="username" label="Username"/>
    <s:password name="password" label="Password"/>
    <s:submit value="Sign in"/>
  </s:form>
</body>
</html>
