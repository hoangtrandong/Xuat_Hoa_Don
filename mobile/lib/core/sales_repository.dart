import 'api_client.dart';

class SalesRepository {
  SalesRepository._();

  static final SalesRepository instance = SalesRepository._();

  Future<List<Map<String, dynamic>>> fetchCustomers({String? search}) async {
    final res = await ApiClient.instance.dio.get(
      '/customers',
      queryParameters: {
        if (search != null && search.trim().isNotEmpty) 'search': search.trim(),
        'limit': 200,
      },
    );
    return _extractList(res.data);
  }

  Future<List<Map<String, dynamic>>> fetchProducts({String? search}) async {
    final res = await ApiClient.instance.dio.get(
      '/products',
      queryParameters: {
        if (search != null && search.trim().isNotEmpty) 'search': search.trim(),
        'limit': 200,
      },
    );
    return _extractList(res.data);
  }

  Future<Map<String, dynamic>> createOrder(Map<String, dynamic> payload) async {
    final res = await ApiClient.instance.dio.post('/sales', data: payload);
    return Map<String, dynamic>.from(res.data as Map);
  }

  Future<Map<String, dynamic>> createPayment(Map<String, dynamic> payload) async {
    final res = await ApiClient.instance.dio.post('/payments', data: payload);
    return Map<String, dynamic>.from(res.data as Map);
  }

  static List<Map<String, dynamic>> _extractList(dynamic data) {
    if (data is List) {
      return data.whereType<Map<String, dynamic>>().toList();
    }
    if (data is Map && data['items'] is List) {
      return (data['items'] as List).whereType<Map<String, dynamic>>().toList();
    }
    return const [];
  }
}
