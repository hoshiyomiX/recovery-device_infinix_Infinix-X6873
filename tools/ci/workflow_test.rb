require 'psych'

def check_keys(node)
  if node.mapping?
    names = node.children.each_slice(2).map { |key, _| key.value }
    raise 'duplicate key' unless names == names.uniq
  end
  node.children&.each { |child| check_keys(child) }
end

def workflow(name)
  raw = File.read(".github/workflows/#{name}.yml")
  check_keys(Psych.parse(raw))
  doc = Psych.safe_load(raw, aliases: false)
  raise 'permissions' unless doc.fetch('permissions') == {'contents'=>'read'}
  doc.fetch('jobs').each_value do |job|
    raise 'job permissions' if job.key?('permissions')
    job.fetch('steps', []).each do |step|
      next unless step.key?('uses')
      raise 'action' unless step['uses'] == 'actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1'
      raise 'credentials' unless step.dig('with','persist-credentials') == false
      raise 'ref' unless step.dig('with','ref') == '${{ github.sha }}'
    end
  end
  doc
end

host = workflow('host')
raise 'host events' unless host.fetch('on').keys.sort == %w[pull_request push workflow_call]
job = host.fetch('jobs').fetch('host')
raise 'timeout' unless job['timeout-minutes'] == 10
raise 'host commands' unless job['steps'].filter_map { |s| s['run'] } == [
  'ruby tools/ci/workflow_test.rb', 'bash tools/ci/lint.sh', 'python3 -B tools/check_fox.py host'
]
pilot = workflow('orfox_X6873')
raise 'manual only' unless pilot.fetch('on').keys == ['workflow_dispatch']
raise 'pilot host' unless pilot.dig('jobs','host','uses') == './.github/workflows/host.yml'
fox = pilot.fetch('jobs').fetch('fox')
raise 'pilot dependencies' unless fox['needs'] == %w[authorize host]
raise 'source only' unless fox.dig('env','MODE') == 'source'
raise 'pilot commands' unless fox['steps'].filter_map { |s| s['run'] } == [
  'bash tools/ci/run.sh authorize', 'bash tools/ci/run.sh prepare', 'bash tools/ci/run.sh sync',
  'bash tools/ci/run.sh verify-source', 'python3 -B tools/ci/report.py'
]
