import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';

import '../app_store.dart';
import 'api_client.dart';

enum AppWorkMode { sales, delivery }

class DistributorOption {
  final int id;
  final String code;
  final String name;
  final String taxCode;

  const DistributorOption({
    required this.id,
    required this.code,
    required this.name,
    required this.taxCode,
  });

  factory DistributorOption.fromJson(Map<String, dynamic> json) {
    return DistributorOption(
      id: (json['id'] as num?)?.toInt() ?? 0,
      code: (json['code'] as String?) ?? '',
      name: (json['name'] as String?) ?? '',
      taxCode: (json['tax_code'] as String?) ?? '',
    );
  }
}

class AuthUser {
  final int id;
  final String username;
  final String fullName;
  final String? employeeCode;
  final String? employeeName;
  final int? distributorId;
  final String? distributorCode;
  final String? distributorName;
  final List<String> roles;
  final List<String> permissions;
  final bool isAdmin;
  final bool isSuperAdmin;

  const AuthUser({
    required this.id,
    required this.username,
    required this.fullName,
    this.employeeCode,
    this.employeeName,
    this.distributorId,
    this.distributorCode,
    this.distributorName,
    this.roles = const [],
    this.permissions = const [],
    this.isAdmin = false,
    this.isSuperAdmin = false,
  });

  factory AuthUser.fromJson(Map<String, dynamic> json) {
    return AuthUser(
      id: (json['id'] as num?)?.toInt() ?? 0,
      username: (json['username'] as String?) ?? '',
      fullName: (json['full_name'] as String?) ?? (json['username'] as String? ?? ''),
      employeeCode: json['employee_code'] as String?,
      employeeName: json['employee_name'] as String?,
      distributorId: (json['distributor_id'] as num?)?.toInt(),
      distributorCode: json['distributor_code'] as String?,
      distributorName: json['distributor_name'] as String?,
      roles: (json['roles'] as List<dynamic>?)
              ?.map((e) => e.toString())
              .toList() ??
          const [],
      permissions: (json['permissions'] as List<dynamic>?)
              ?.map((e) => e.toString())
              .toList() ??
          const [],
      isAdmin: json['is_admin'] == true,
      isSuperAdmin: json['is_super_admin'] == true,
    );
  }

  bool get canUseDelivery {
    if (isAdmin || isSuperAdmin) return true;
    final lowerRoles = roles.map((r) => r.toLowerCase()).toList();
    return lowerRoles.any(
      (r) =>
          r.contains('delivery') ||
          r.contains('shipper') ||
          r.contains('giao') ||
          r.contains('driver'),
    );
  }

  bool get canUseSales {
    if (isAdmin || isSuperAdmin) return true;
    final lowerRoles = roles.map((r) => r.toLowerCase()).toList();
    if (lowerRoles.isEmpty) return true;
    final deliveryOnly = canUseDelivery &&
        !lowerRoles.any(
          (r) => r.contains('sale') || r.contains('ban') || r.contains('nvbh'),
        );
    return !deliveryOnly;
  }

  AppWorkMode get defaultWorkMode {
    if (canUseDelivery && !canUseSales) return AppWorkMode.delivery;
    return AppWorkMode.sales;
  }
}

class AuthService extends ChangeNotifier {
  AuthService._();

  static final AuthService instance = AuthService._();

  AuthUser? _currentUser;
  AppWorkMode _workMode = AppWorkMode.sales;
  bool _isDemoMode = false;
  bool _initialized = false;

  AuthUser? get currentUser => _currentUser;
  AppWorkMode get workMode => _workMode;
  bool get isDemoMode => _isDemoMode;
  bool get isAuthenticated => _currentUser != null;
  bool get initialized => _initialized;

  Future<void> init() async {
    await ApiClient.instance.init();
    if (ApiClient.instance.hasToken) {
      try {
        await fetchMe();
      } catch (_) {
        await ApiClient.instance.setToken(null);
        _currentUser = null;
      }
    }
    _initialized = true;
    notifyListeners();
  }

  void setWorkMode(AppWorkMode mode) {
    if (_workMode == mode) return;
    _workMode = mode;
    notifyListeners();
  }

  Future<List<DistributorOption>> fetchDistributors() async {
    final res = await ApiClient.instance.dio.get('/auth/distributors');
    final data = res.data;
    if (data is List) {
      return data
          .whereType<Map<String, dynamic>>()
          .map(DistributorOption.fromJson)
          .toList();
    }
    return const [];
  }

  Future<void> login({
    required String username,
    required String password,
    int? distributorId,
    String? companyCode,
  }) async {
    final res = await ApiClient.instance.dio.post(
      '/auth/login',
      data: {
        'username': username.trim(),
        'password': password,
        if (distributorId != null) 'distributor_id': distributorId,
        if (companyCode != null && companyCode.trim().isNotEmpty)
          'company_code': companyCode.trim(),
      },
    );

    final data = res.data as Map<String, dynamic>;
    final token = data['access_token'] as String?;
    if (token == null || token.isEmpty) {
      throw Exception('Không nhận được token từ máy chủ.');
    }

    await ApiClient.instance.setToken(token);
    _isDemoMode = false;
    await fetchMe();
  }

  Future<void> fetchMe() async {
    final res = await ApiClient.instance.dio.get('/auth/me');
    final data = res.data as Map<String, dynamic>;
    _currentUser = AuthUser.fromJson(data);
    _workMode = _currentUser!.defaultWorkMode;
    notifyListeners();
    AppStore.instance.loadFromServer();
  }

  void enterDemoMode({AppWorkMode mode = AppWorkMode.sales}) {
    _isDemoMode = true;
    _currentUser = const AuthUser(
      id: 0,
      username: 'demo',
      fullName: 'Nhân viên Demo',
      employeeCode: 'NV-DEMO',
      employeeName: 'Nhân viên Demo',
      distributorName: 'Chế độ Demo Offline',
      roles: ['sales', 'delivery'],
      isAdmin: true,
    );
    _workMode = mode;
    notifyListeners();
  }

  Future<void> logout() async {
    await ApiClient.instance.setToken(null);
    _currentUser = null;
    _isDemoMode = false;
    notifyListeners();
  }

  static String formatDioError(Object error) {
    if (error is DioException) {
      final data = error.response?.data;
      if (data is Map && data['detail'] != null) {
        return data['detail'].toString();
      }
      if (error.type == DioExceptionType.connectionTimeout ||
          error.type == DioExceptionType.connectionError) {
        return 'Không kết nối được tới máy chủ. Kiểm tra lại địa chỉ API hoặc mạng.';
      }
      return error.message ?? 'Lỗi kết nối máy chủ.';
    }
    return error.toString().replaceFirst('Exception: ', '');
  }
}
