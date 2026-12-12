"use strict";
const schema = '/api/openapi.json';
if (location.pathname === '/api/redoc') {
    Redoc.init(schema, { disableGoogleFont: true }, document.getElementById('api-reference'));
}
else {
    SwaggerUIBundle({ url: schema, dom_id: '#api-reference', validatorUrl: null, deepLinking: true });
}
//# sourceMappingURL=docs-init.js.map