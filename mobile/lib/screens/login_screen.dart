import 'package:flutter/material.dart';

import '../core/api_client.dart';
import '../core/auth_service.dart';

class LoginScreen extends StatefulWidget {
  const LoginScreen({super.key});

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen> {
  final _formKey = GlobalKey<FormState>();
  final _usernameCtrl = TextEditingController();
  final _passwordCtrl = TextEditingController();
  final _companyCodeCtrl = TextEditingController();

  List<DistributorOption> _distributors = const [];
  DistributorOption? _selectedDistributor;
  bool _loadingDistributors = false;
  bool _submitting = false;
  bool _obscurePassword = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _loadDistributors();
  }

  @override
  void dispose() {
    _usernameCtrl.dispose();
    _passwordCtrl.dispose();
    _companyCodeCtrl.dispose();
    super.dispose();
  }

  Future<void> _loadDistributors() async {
    setState(() {
      _loadingDistributors = true;
      _error = null;
    });
    try {
      final list = await AuthService.instance.fetchDistributors();
      if (!mounted) return;
      setState(() {
        _distributors = list;
        if (list.isNotEmpty && _selectedDistributor == null) {
          _selectedDistributor = list.first;
        }
      });
    } catch (_) {
      // Server may not be configured yet; allow manual company_code or config dialog
    } finally {
      if (mounted) {
        setState(() => _loadingDistributors = false);
      }
    }
  }

  Future<void> _submit() async {
    if (!_formKey.currentState!.validate()) return;
    setState(() {
      _submitting = true;
      _error = null;
    });
    try {
      await AuthService.instance.login(
        username: _usernameCtrl.text,
        password: _passwordCtrl.text,
        distributorId: _selectedDistributor?.id,
        companyCode: _companyCodeCtrl.text,
      );
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = AuthService.formatDioError(e);
      });
    } finally {
      if (mounted) {
        setState(() => _submitting = false);
      }
    }
  }

  Future<void> _openServerConfigDialog() async {
    final ctrl = TextEditingController(text: ApiClient.instance.baseUrl);
    final saved = await showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: const Text('Cấu hình Máy chủ API'),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            const Text(
              'Nhập địa chỉ Backend FastAPI (ví dụ: https://api.congty.vn/api/v1 hoặc http://192.168.1.10:8000/api/v1)',
              style: TextStyle(fontSize: 12, color: Colors.black54),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: ctrl,
              decoration: const InputDecoration(
                labelText: 'Base URL',
                border: OutlineInputBorder(),
              ),
              keyboardType: TextInputType.url,
            ),
          ],
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: const Text('Hủy'),
          ),
          FilledButton(
            onPressed: () async {
              await ApiClient.instance.setBaseUrl(ctrl.text);
              if (ctx.mounted) Navigator.pop(ctx, true);
            },
            child: const Text('Lưu'),
          ),
        ],
      ),
    );
    ctrl.dispose();
    if (saved == true) {
      _loadDistributors();
    }
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    return Scaffold(
      appBar: AppBar(
        title: const Text('DMS Mobile'),
        actions: [
          IconButton(
            tooltip: 'Cấu hình máy chủ API',
            icon: const Icon(Icons.settings_outlined),
            onPressed: _openServerConfigDialog,
          ),
        ],
      ),
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(20),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Form(
                key: _formKey,
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: [
                    Icon(Icons.local_shipping_outlined, size: 56, color: cs.primary),
                    const SizedBox(height: 12),
                    Text(
                      'Đăng nhập Nhân viên',
                      textAlign: TextAlign.center,
                      style: Theme.of(context).textTheme.headlineSmall?.copyWith(
                            fontWeight: FontWeight.bold,
                          ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      'Dành cho Nhân viên Bán hàng & Giao hàng',
                      textAlign: TextAlign.center,
                      style: Theme.of(context)
                          .textTheme
                          .bodyMedium
                          ?.copyWith(color: Colors.black54),
                    ),
                    const SizedBox(height: 24),
                    if (_distributors.isNotEmpty) ...[
                      DropdownButtonFormField<DistributorOption>(
                        initialValue: _selectedDistributor,
                        isExpanded: true,
                        decoration: const InputDecoration(
                          labelText: 'Nhà phân phối',
                          prefixIcon: Icon(Icons.business_outlined),
                          border: OutlineInputBorder(),
                        ),
                        items: _distributors
                            .map(
                              (d) => DropdownMenuItem(
                                value: d,
                                child: Text(
                                  '${d.code} - ${d.name}',
                                  overflow: TextOverflow.ellipsis,
                                ),
                              ),
                            )
                            .toList(),
                        onChanged: (v) => setState(() => _selectedDistributor = v),
                      ),
                    ] else ...[
                      TextFormField(
                        controller: _companyCodeCtrl,
                        decoration: InputDecoration(
                          labelText: 'Mã Nhà phân phối (tùy chọn)',
                          prefixIcon: const Icon(Icons.business_outlined),
                          border: const OutlineInputBorder(),
                          suffixIcon: _loadingDistributors
                              ? const Padding(
                                  padding: EdgeInsets.all(12),
                                  child: SizedBox(
                                    width: 16,
                                    height: 16,
                                    child: CircularProgressIndicator(strokeWidth: 2),
                                  ),
                                )
                              : IconButton(
                                  tooltip: 'Tải lại danh sách NPP',
                                  icon: const Icon(Icons.refresh),
                                  onPressed: _loadDistributors,
                                ),
                        ),
                      ),
                    ],
                    const SizedBox(height: 14),
                    TextFormField(
                      controller: _usernameCtrl,
                      textInputAction: TextInputAction.next,
                      decoration: const InputDecoration(
                        labelText: 'Tên đăng nhập',
                        prefixIcon: Icon(Icons.person_outline),
                        border: OutlineInputBorder(),
                      ),
                      validator: (v) =>
                          (v == null || v.trim().isEmpty) ? 'Vui lòng nhập tên đăng nhập' : null,
                    ),
                    const SizedBox(height: 14),
                    TextFormField(
                      controller: _passwordCtrl,
                      obscureText: _obscurePassword,
                      textInputAction: TextInputAction.done,
                      onFieldSubmitted: (_) => _submit(),
                      decoration: InputDecoration(
                        labelText: 'Mật khẩu',
                        prefixIcon: const Icon(Icons.lock_outline),
                        border: const OutlineInputBorder(),
                        suffixIcon: IconButton(
                          icon: Icon(
                            _obscurePassword
                                ? Icons.visibility_outlined
                                : Icons.visibility_off_outlined,
                          ),
                          onPressed: () =>
                              setState(() => _obscurePassword = !_obscurePassword),
                        ),
                      ),
                      validator: (v) =>
                          (v == null || v.isEmpty) ? 'Vui lòng nhập mật khẩu' : null,
                    ),
                    if (_error != null) ...[
                      const SizedBox(height: 12),
                      Container(
                        padding: const EdgeInsets.all(10),
                        decoration: BoxDecoration(
                          color: Colors.red.shade50,
                          borderRadius: BorderRadius.circular(8),
                          border: Border.all(color: Colors.red.shade200),
                        ),
                        child: Text(
                          _error!,
                          style: TextStyle(color: Colors.red.shade800, fontSize: 13),
                        ),
                      ),
                    ],
                    const SizedBox(height: 20),
                    FilledButton.icon(
                      onPressed: _submitting ? null : _submit,
                      icon: _submitting
                          ? const SizedBox(
                              width: 18,
                              height: 18,
                              child: CircularProgressIndicator(
                                strokeWidth: 2,
                                color: Colors.white,
                              ),
                            )
                          : const Icon(Icons.login),
                      label: Text(_submitting ? 'Đang đăng nhập...' : 'Đăng nhập'),
                      style: FilledButton.styleFrom(
                        padding: const EdgeInsets.symmetric(vertical: 14),
                      ),
                    ),
                    const SizedBox(height: 12),
                    OutlinedButton.icon(
                      onPressed: _submitting
                          ? null
                          : () => AuthService.instance.enterDemoMode(),
                      icon: const Icon(Icons.offline_bolt_outlined),
                      label: const Text('Dùng thử chế độ Demo Offline'),
                    ),
                    const SizedBox(height: 12),
                    Text(
                      'API: ${ApiClient.instance.baseUrl}',
                      textAlign: TextAlign.center,
                      style: const TextStyle(fontSize: 11, color: Colors.black45),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}
