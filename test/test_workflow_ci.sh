#!/bin/sh
set -eu

repository_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ruby -ryaml - "$repository_root/.github/workflows/ci.yml" <<'RUBY'
workflow = YAML.load_file(ARGV.fetch(0))
jobs = workflow.fetch('jobs')
hosted = jobs.fetch('python')
abort 'expected a hosted Linux job' unless hosted.fetch('runs-on') == 'ubuntu-latest'
hosted_commands = hosted.fetch('steps').filter_map { |step| step['run'] }.join("\n")
%w[lint test-portable docs-check workflow-security-test build].each do |target|
  abort "hosted CI is missing #{target}" unless hosted_commands.split.include?(target)
end
macos = jobs.fetch('macos')
abort 'expected a hosted macOS job' unless macos.fetch('runs-on') == 'macos-15'
macos_commands = macos.fetch('steps').filter_map { |step| step['run'] }.join("\n")
%w[test-portable test-platform test-apfs build].each do |target|
  abort "macOS CI is missing #{target}" unless macos_commands.split.include?(target)
end
native = jobs.fetch('native')
abort 'native suite requires the qualified runner' unless native.fetch('runs-on').include?('yeokcham-native')
abort 'native runner requires opt-in dispatch from main' unless native.fetch('if') == "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' && inputs.native"
abort 'native CI must run the full suite' unless native.fetch('steps').any? { |step| step['run'] == 'make test' }
RUBY
