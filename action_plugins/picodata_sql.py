import posixpath

from ansible.plugins.action import ActionBase


class ActionModule(ActionBase):
    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        task_vars = task_vars or {}
        module_args = self._task.args.copy()

        if "picodata_bin" not in module_args:
            bin_dir = self._templar.template(task_vars.get("bin_dir", "/usr/bin"))
            module_args["picodata_bin"] = posixpath.join(
                str(bin_dir), "picodata"
            )

        result.update(
            self._execute_module(
                module_args=module_args,
                task_vars=task_vars,
                wrap_async=self._task.async_val,
            )
        )
        return result
