<%@ taglib prefix="c" uri="http://java.sun.com/jsp/jstl/core" %>
<%@ taglib prefix="fmt" uri="http://java.sun.com/jsp/jstl/fmt" %>
<html>
<body>
  <c:if test="${not empty user}">
    <p>Hello, <c:out value="${user.name}"/>!</p>
  </c:if>
  <table>
    <c:forEach items="${accounts}" var="acct">
      <tr><td><c:out value="${acct.id}"/></td>
          <td><fmt:formatNumber value="${acct.balance}" type="currency"/></td></tr>
    </c:forEach>
  </table>
</body>
</html>
