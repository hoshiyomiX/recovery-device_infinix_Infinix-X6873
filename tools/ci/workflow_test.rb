require 'psych'

CLEANER = 'endersonmenezes/free-disk-space@4516616667e257a13e9a7738695253958f4bb4c6'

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
  doc.fetch('jobs').each do |id, job|
    raise 'job condition' if job.key?('if')
    raise 'continue' if job.key?('continue-on-error')
    raise 'job permissions' if job.key?('permissions')
    job.fetch('steps', []).each do |step|
      raise 'continue' if step.key?('continue-on-error')
      raise 'raw expression' if step.fetch('run','').include?('${{')
      next unless step.key?('uses')
      if name=='fox14-build' && id=='fox'
        next if step['id']=='cleaner' && step['uses']==CLEANER
        next if step['id']=='upload' && step['uses']=='actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9'
      end
      raise 'action' unless step['uses'] == 'actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1'
      checkout = {'persist-credentials'=>false,'ref'=>'${{ github.sha }}'}
      checkout['fetch-depth'] = 0 if id=='fox'
      raise 'checkout' unless step['with']==checkout && step.keys.sort==%w[uses with]
    end
  end
  doc
end

host = workflow('host')
raise 'host events' unless host.fetch('on') == {'push'=>{'branches'=>%w[twrp-12.1 x6873/fox14-sp02]},
  'pull_request'=>{'branches'=>%w[twrp-12.1 x6873/fox14-sp02]},'workflow_call'=>nil}
raise 'host jobs' unless host['jobs'].keys == ['host']
job = host.fetch('jobs').fetch('host')
raise 'timeout' unless job['timeout-minutes'] == 10 && job['steps'].size == 4 && job['steps'].first.key?('uses')
raise 'host commands' unless job['steps'].drop(1) == [
  {'run'=>'ruby tools/ci/workflow_test.rb'}, {'run'=>'bash tools/ci/lint.sh'}, {'run'=>'python3 -B tools/check_fox.py host'}
]
raise 'workflow set' unless Dir['.github/workflows/*.{yml,yaml}'].sort.map { |p| File.basename(p) } == %w[fox14-build.yml host.yml]
pilot = workflow('fox14-build')
raise 'manual only' unless pilot.fetch('on') == {'workflow_dispatch'=>nil}
raise 'jobs' unless pilot['jobs'].keys.sort == %w[authorize fox host]
raise 'auth' unless pilot.dig('jobs','authorize','timeout-minutes') == 3 && pilot.dig('jobs','host','needs')=='authorize'
deny = ["github.event_name != 'workflow_dispatch'",
        "github.repository != 'hoshiyomiX/recovery-device_infinix_Infinix-X6873'",
        "github.ref != 'refs/heads/x6873/fox14-sp02'",
        'github.actor_id != github.repository_owner_id',
        'github.triggering_actor != github.actor', "github.run_attempt != '1'"].join(' || ')
raise 'authorization steps' unless pilot.dig('jobs','authorize','steps') == [
  {'if'=>deny,'run'=>'exit 1'}, {'run'=>"echo 'Build authorized'"}
]
raise 'secrets' if pilot['jobs'].values.any? { |job| job.key?('secrets') }
raise 'pilot host' unless pilot.dig('jobs','host','uses') == './.github/workflows/host.yml'
fox = pilot.fetch('jobs').fetch('fox')
raise 'pilot dependencies' unless fox['needs'] == %w[authorize host]
raise 'runner' unless fox['runs-on']=='ubuntu-24.04' && fox['timeout-minutes']==240
raise 'steps' unless fox['steps'].filter_map { |s| s['id'] } == %w[auth prepare cleaner capacity sync compile inspect swap_cleanup report upload]
upload = fox['steps'].last
raise 'order' unless fox['steps'].map { |s| s['timeout-minutes'] } == [nil,1,15,8,5,50,135,10,3,2,3]
raise 'checkout' unless fox['steps'].first.key?('uses')
raise 'actions' unless fox['steps'].count { |s| s.key?('uses') } == 3
step = fox['steps'][3]
raise 'cleaner' unless step.keys.sort == %w[id if timeout-minutes uses with] && step['uses']==CLEANER
raise 'cleaner condition' unless step['if']=="${{ success() && runner.environment == 'github-hosted' && steps.auth.outcome == 'success' && steps.prepare.outcome == 'success' && steps.prepare.outputs.folders != '' }}"
expected_cleaner_inputs = {'principal_dir'=>'${{ runner.temp }}','remove_folders'=>'${{ steps.prepare.outputs.folders }}',
  'rm_cmd'=>'rm','remove_android'=>'false','remove_dotnet'=>'false','remove_haskell'=>'false',
  'remove_tool_cache'=>'false','remove_swap'=>'false','remove_packages'=>'false','remove_packages_one_command'=>'false'}
raise 'cleaner inputs' unless step.fetch('with') == expected_cleaner_inputs
raise 'capacity condition' unless fox['steps'][4]['if']=="${{ success() && steps.prepare.outcome == 'success' }}"
raise 'sync condition' unless fox['steps'][5]['if']=="${{ success() && steps.capacity.outcome == 'success' }}"
raise 'cleanup condition' unless fox['steps'][8]['if']=="${{ !cancelled() && steps.auth.outcome == 'success' && steps.capacity.outcome != 'skipped' }}"
raise 'unexpected condition' if fox['steps'].values_at(0,1,2,6,7).any? { |s| s.key?('if') }
runner = {'RUNNER_KIND'=>'${{ runner.environment }}'}
report = {'PREPARE'=>'${{ steps.prepare.outcome }}','CLEANER'=>'${{ steps.cleaner.outcome }}',
  'CAPACITY'=>'${{ steps.capacity.outcome }}','SYNC_RESULT'=>'${{ steps.sync.outcome }}',
  'COMPILE'=>'${{ steps.compile.outcome }}','INSPECT'=>'${{ steps.inspect.outcome }}',
  'SWAP_CLEANUP'=>'${{ steps.swap_cleanup.outcome }}'}
raise 'job env' unless fox['env']=={'OWNER_ID'=>'${{ github.repository_owner_id }}','TRIGGERING_ACTOR'=>'${{ github.triggering_actor }}'}
raise 'step env' unless fox['steps'].map { |s| s['env'] } == [nil,nil,runner,nil,runner.merge('CLEANER'=>report['CLEANER']),runner,runner,runner,runner,report,nil]
raise 'upload action' unless upload['uses']=='actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9'
raise 'upload condition' unless upload['if']=="${{ !cancelled() && steps.auth.outcome == 'success' && steps.report.outputs.report_ready == 'true' }}"
raise 'report condition' unless fox['steps'][-2]['if']=="${{ !cancelled() && steps.auth.outcome == 'success' }}"
raise 'upload options' unless upload['with'].keys.sort==%w[if-no-files-found name path retention-days]
raise 'upload name' unless upload.dig('with','name')=='fox14-report-${{ github.run_id }}-${{ github.run_attempt }}'
raise 'concurrency' unless fox['concurrency']=={'group'=>'x6873-fox14-manual','cancel-in-progress'=>false}
raise 'upload' unless upload.dig('with','path') == '${{ runner.temp }}/fox14-${{ github.run_id }}-${{ github.run_attempt }}/public/report.json' && upload.dig('with','retention-days')==7 && upload.dig('with','if-no-files-found')=='error'
raise 'pilot commands' unless fox['steps'].filter_map { |s| s['run'] } == [
  'bash tools/ci/run.sh authorize', 'bash tools/ci/run.sh prepare', 'bash tools/ci/run.sh capacity', 'bash tools/ci/run.sh sync',
  'bash tools/ci/run.sh compile', 'bash tools/ci/run.sh inspect', 'bash tools/ci/run.sh swap_cleanup',
  'python3 -B tools/ci/report.py'
]
