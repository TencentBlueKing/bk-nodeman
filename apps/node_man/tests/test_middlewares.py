# -*- coding: utf-8 -*-
"""
TencentBlueKing is pleased to support the open source community by making 蓝鲸智云-节点管理(BlueKing-BK-NODEMAN) available.
Copyright (C) 2017-2022 THL A29 Limited, a Tencent company. All rights reserved.
Licensed under the MIT License (the "License"); you may not use this file except in compliance with the License.
You may obtain a copy of the License at https://opensource.org/licenses/MIT
Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
specific language governing permissions and limitations under the License.
"""
import json
import os
from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings

from apps.middlewares import ApiGatewayForceVerifyMiddleware

# 伪造的 X-Bkapi-JWT：未知 kid 且签名为随意文本
FAKE_JWT = (
    "eyJhbGciOiAiUlM1MTIiLCAidHlwIjogIkpXVCIsICJraWQiOiAibm90aGluZyJ9."
    "eyJpc3MiOiAibm90aGluZyJ9.bm8gc2lnbmF0dXJl"
)


class ApiGatewayForceVerifyMiddlewareTestCase(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.middleware = ApiGatewayForceVerifyMiddleware(lambda request: None)
        self.view = lambda request: None

    def _make_request(self, jwt_header=None):
        headers = {}
        if jwt_header is not None:
            headers["HTTP_X_BKAPI_JWT"] = jwt_header
        request = self.factory.get("/api/v2/host/", **headers)
        # 模拟 blueapps.middleware.request_provider.RequestProvider 基于请求头的判断
        request.is_bk_jwt = lambda: bool(request.META.get("HTTP_X_BKAPI_JWT", ""))
        return request

    @override_settings(BK_BACKEND_CONFIG=False, DEBUG=False)
    def test_forged_jwt_header_is_rejected_in_web_mode(self):
        request = self._make_request(FAKE_JWT)
        self.middleware.process_request(request)
        # 未经过 apigw_manager 验签的请求头，不应被视为 JWT 登录态
        self.assertFalse(request.is_bk_jwt())
        response = self.middleware.process_view(request, self.view, (), {})
        self.assertIsNotNone(response)
        self.assertFalse(json.loads(response.content)["result"])

    @override_settings(BK_BACKEND_CONFIG=False, DEBUG=False)
    def test_verified_jwt_passes_in_web_mode(self):
        request = self._make_request(FAKE_JWT)
        self.middleware.process_request(request)
        request.jwt = SimpleNamespace(api_name="bk-nodeman", payload={"user": {"bk_username": "admin"}})
        self.assertTrue(request.is_bk_jwt())
        self.assertIsNone(self.middleware.process_view(request, self.view, (), {}))

    @override_settings(BK_BACKEND_CONFIG=False, DEBUG=False)
    def test_no_jwt_header_in_web_mode_does_not_force_verify(self):
        request = self._make_request()
        self.middleware.process_request(request)
        self.assertFalse(request.is_bk_jwt())
        self.assertIsNone(self.middleware.process_view(request, self.view, (), {}))

    @override_settings(BK_BACKEND_CONFIG=True, DEBUG=False)
    def test_backend_mode_requires_verified_jwt(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BK_BACKEND_ALLOW_SKIP_JWT", None)
            request = self._make_request()
            response = self.middleware.process_view(request, self.view, (), {})
            self.assertIsNotNone(response)
            self.assertFalse(json.loads(response.content)["result"])

            request.jwt = SimpleNamespace(api_name="bk-nodeman", payload={"user": {"bk_username": "admin"}})
            self.assertIsNone(self.middleware.process_view(request, self.view, (), {}))
