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
    raise 'continue' if job.key?('continue-on-error')
    raise 'job permissions' if job.key?('permissions')
    job.fetch('steps', []).each do |step|
      raise 'continue' if step.key?('continue-on-error')
      raise 'raw expression' if step.fetch('run','').include?('${{')
      next unless step.key?('uses')
      next if step['id']=='upload' && name=='fox14-build' && step['uses']=='actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9'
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
raise 'workflow set' unless Dir['.github/workflows/*.{yml,yaml}'].sort.map { |p| File.basename(p) } == %w[fox14-build.yml host.yml]
pilot = workflow('fox14-build')
raise 'manual only' unless pilot.fetch('on') == {'workflow_dispatch'=>nil}
raise 'jobs' unless pilot['jobs'].keys.sort == %w[authorize fox host]
raise 'auth' unless pilot.dig('jobs','authorize','timeout-minutes') == 3 && pilot.dig('jobs','host','needs')=='authorize'
raise 'secrets' if pilot['jobs'].values.any? { |job| job.key?('secrets') }
raise 'pilot host' unless pilot.dig('jobs','host','uses') == './.github/workflows/host.yml'
fox = pilot.fetch('jobs').fetch('fox')
raise 'pilot dependencies' unless fox['needs'] == %w[authorize host]
raise 'runner' unless fox['runs-on']=='ubuntu-24.04' && fox['timeout-minutes']==240
raise 'steps' unless fox['steps'].filter_map { |s| s['id'] } == %w[auth prepare sync compile inspect report upload]
upload = fox['steps'].last
raise 'order' unless fox['steps'].map { |s| s['timeout-minutes'] } == [nil,1,15,60,135,10,2,3]
raise 'checkout' unless fox['steps'].first.dig('with','fetch-depth') == 0
raise 'actions' unless fox['steps'].filter_map { |s| s['uses'] }.size == 2
raise 'upload action' unless upload['uses']=='actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9'
raise 'upload condition' unless upload['if']=="${{ !cancelled() && steps.auth.outcome == 'success' && steps.report.outputs.report_ready == 'true' }}"
raise 'report condition' unless fox['steps'][-2]['if']=="${{ !cancelled() && steps.auth.outcome == 'success' }}"
raise 'upload options' unless upload['with'].keys.sort==%w[if-no-files-found name path retention-days]
raise 'concurrency' unless fox['concurrency']=={'group'=>'x6873-fox14-manual','cancel-in-progress'=>false}
raise 'upload' unless upload.dig('with','path') == '${{ runner.temp }}/fox14-${{ github.run_id }}-${{ github.run_attempt }}/public/report.json' && upload.dig('with','retention-days')==7 && upload.dig('with','if-no-files-found')=='error'
raise 'pilot commands' unless fox['steps'].filter_map { |s| s['run'] } == [
  'bash tools/ci/run.sh authorize', 'bash tools/ci/run.sh prepare', 'bash tools/ci/run.sh sync',
  'bash tools/ci/run.sh compile', 'bash tools/ci/run.sh inspect', 'python3 -B tools/ci/report.py'
]
