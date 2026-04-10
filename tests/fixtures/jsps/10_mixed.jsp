<%@ page contentType="text/html;charset=UTF-8" %>
<%@ taglib prefix="c" uri="http://java.sun.com/jsp/jstl/core" %>
<%@ taglib prefix="s" uri="/struts-tags" %>
<%@ include file="/WEB-INF/jspf/header.jspf" %>
<%
  String mode = request.getParameter("mode");
  if (mode == null) mode = "view";
%>
<html>
<head><title>${pageTitle}</title></head>
<body>
  <h1>Mode: <%= mode %></h1>
  <c:choose>
    <c:when test="${mode == 'edit'}">
      <s:form action="save" method="post">
        <s:textfield name="title" value="${item.title}" />
        <s:submit value="Save"/>
      </s:form>
    </c:when>
    <c:otherwise>
      <table>
        <c:forEach items="${items}" var="i">
          <tr><td>${i.id}</td><td>${i.title}</td></tr>
        </c:forEach>
      </table>
    </c:otherwise>
  </c:choose>
  <jsp:include page="footer.jsp"/>
</body>
</html>
