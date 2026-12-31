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
from unittest import mock

from django.test import RequestFactory, SimpleTestCase

from apps.backend.components.collections.plugin import InstallPackageService, UnInstallPackageService
from apps.exceptions import ValidationError as AppValidationError
from apps.node_man.handlers.permission import NoGenericCalls
from apps.node_man.handlers.plugin import PluginHandler
from apps.node_man.models import validate_pkg_name
from apps.node_man.serializers.plugin import ProcessPackageSerializer
from apps.node_man.views.host_v2 import HostV2ViewSet
from apps.node_man.views.plugin import PackagesViews, PluginViewSet


class NoGenericCallsTestCase(SimpleTestCase):
    def setUp(self):
        self.permission = NoGenericCalls()
        self.request = RequestFactory().get("/")

    def _view(self, view_cls, action):
        view = view_cls()
        view.action = action
        return view

    def test_generic_actions_are_denied(self):
        for view_cls in (HostV2ViewSet, PluginViewSet, PackagesViews):
            for action in ("create", "retrieve", "update", "partial_update", "destroy"):
                self.assertFalse(self.permission.has_permission(self.request, self._view(view_cls, action)))

    def test_implicit_list_is_denied(self):
        for view_cls in (HostV2ViewSet, PluginViewSet):
            self.assertFalse(self.permission.has_permission(self.request, self._view(view_cls, "list")))

    def test_explicit_actions_are_allowed(self):
        for view_cls, action in (
            (HostV2ViewSet, "search"),
            (HostV2ViewSet, "agent_status"),
            (HostV2ViewSet, "node_statistic"),
            (PluginViewSet, "operate"),
            (PluginViewSet, "search"),
            (PackagesViews, "list"),
        ):
            self.assertTrue(self.permission.has_permission(self.request, self._view(view_cls, action)))


class ValidatePkgNameTestCase(SimpleTestCase):
    def test_valid_names(self):
        for name in ("bkmonitorbeat-3.1.tgz", "test1.tar", "plugin_v2.0.1-linux_x86_64.tgz"):
            validate_pkg_name(name)

    def test_malicious_names_are_rejected(self):
        for name in (
            "changed-by-a-stranger.tgz; id",
            "$(whoami).tgz",
            "../evil.tgz",
            "pkg name.tgz",
            "pkg'name.tgz",
            ".hidden.tgz",
            "中文.tgz",
        ):
            with self.assertRaises(AppValidationError):
                validate_pkg_name(name)

    def test_serializer_rejects_malicious_pkg_name(self):
        serializer = ProcessPackageSerializer(data={"pkg_name": "bad; touch /tmp/pwned.tgz"})
        with self.assertRaises(AppValidationError):
            serializer.is_valid(raise_exception=True)

    def test_script_param_generation_rejects_malicious_pkg_name(self):
        malicious_package = mock.Mock(pkg_name="bad.tgz; touch /tmp/pwned", project="bkmonitorbeat")
        for service_cls in (InstallPackageService, UnInstallPackageService):
            service = service_cls()
            with mock.patch.object(
                service, "get_agent_config_by_process_status", return_value={"setup_path": "/tmp", "temp_path": "/tmp"}
            ), mock.patch.object(
                service, "get_package_by_process_status", return_value=malicious_package
            ):
                with self.assertRaises(AppValidationError):
                    service.generate_script_params_by_process_status(mock.Mock(group_id=None), mock.Mock())


class PluginOperateScopeTestCase(SimpleTestCase):
    @mock.patch("apps.node_man.handlers.plugin.operate_validator")
    @mock.patch("apps.node_man.handlers.plugin.Host.objects.filter")
    @mock.patch("apps.node_man.handlers.plugin.CmdbHandler")
    def test_operate_scopes_hosts_to_user_permitted_biz(self, mock_cmdb, mock_host_filter, mock_validator):
        mock_cmdb.return_value.biz_id_name.return_value = {2: "payments"}
        mock_host_filter.return_value.values.return_value = []
        mock_validator.return_value = ([], [])

        PluginHandler.operate(
            {"bk_host_id": [101], "job_type": "MAIN_STOP_PLUGIN", "plugin_params_list": []}, "mallory"
        )

        _, kwargs = mock_host_filter.call_args
        self.assertEqual(kwargs["bk_host_id__in"], [101])
        self.assertEqual(set(kwargs["bk_biz_id__in"]), {2})
        mock_cmdb.return_value.check_biz_permission.assert_not_called()
