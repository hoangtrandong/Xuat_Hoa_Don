import 'package:dio/dio.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

class ApiClient {
  ApiClient._();

  static final ApiClient instance = ApiClient._();

  static const String _keyBaseUrl = 'dms_api_base_url';
  static const String _keyToken = 'dms_access_token';
  static const String defaultBaseUrl = 'http://10.0.2.2:8000/api/v1';

  final FlutterSecureStorage _secureStorage = const FlutterSecureStorage();

  String _baseUrl = defaultBaseUrl;
  String? _token;
  Dio? _dio;

  String get baseUrl => _baseUrl;
  String? get token => _token;
  bool get hasToken => _token != null && _token!.isNotEmpty;

  Future<void> init() async {
    final prefs = await SharedPreferences.getInstance();
    _baseUrl = _normalizeUrl(prefs.getString(_keyBaseUrl) ?? defaultBaseUrl);
    _token = await _secureStorage.read(key: _keyToken);
    _rebuildDio();
  }

  Future<void> setBaseUrl(String url) async {
    _baseUrl = _normalizeUrl(url);
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_keyBaseUrl, _baseUrl);
    _rebuildDio();
  }

  Future<void> setToken(String? token) async {
    _token = token;
    if (token == null || token.isEmpty) {
      await _secureStorage.delete(key: _keyToken);
    } else {
      await _secureStorage.write(key: _keyToken, value: token);
    }
  }

  Dio get dio {
    if (_dio == null) {
      _rebuildDio();
    }
    return _dio!;
  }

  void _rebuildDio() {
    _dio = Dio(
      BaseOptions(
        baseUrl: _baseUrl,
        connectTimeout: const Duration(seconds: 12),
        receiveTimeout: const Duration(seconds: 20),
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
        },
      ),
    );

    _dio!.interceptors.add(
      InterceptorsWrapper(
        onRequest: (options, handler) {
          if (_token != null && _token!.isNotEmpty) {
            options.headers['Authorization'] = 'Bearer $_token';
          }
          handler.next(options);
        },
      ),
    );
  }

  static String _normalizeUrl(String raw) {
    var s = raw.trim();
    if (s.isEmpty) return defaultBaseUrl;
    while (s.endsWith('/')) {
      s = s.substring(0, s.length - 1);
    }
    if (!s.endsWith('/api/v1')) {
      s = '$s/api/v1';
    }
    return s;
  }
}
