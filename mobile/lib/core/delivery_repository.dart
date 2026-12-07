import 'api_client.dart';

class DeliveryOrderItem {
  final int id;
  final String code;
  final String customerName;
  final String customerAddress;
  final String customerPhone;
  final String status;
  final double totalAmount;
  final String? plannedDate;
  final String? note;

  const DeliveryOrderItem({
    required this.id,
    required this.code,
    required this.customerName,
    required this.customerAddress,
    required this.customerPhone,
    required this.status,
    required this.totalAmount,
    this.plannedDate,
    this.note,
  });

  factory DeliveryOrderItem.fromJson(Map<String, dynamic> json) {
    return DeliveryOrderItem(
      id: (json['id'] as num?)?.toInt() ?? 0,
      code: (json['code'] ?? json['do_code'] ?? '#${json['id'] ?? ''}').toString(),
      customerName: (json['customer_name'] ?? 'Khách hàng').toString(),
      customerAddress: (json['customer_address'] ?? '').toString(),
      customerPhone: (json['customer_phone'] ?? '').toString(),
      status: (json['status'] ?? 'pending').toString(),
      totalAmount: (json['total_amount'] as num?)?.toDouble() ??
          (json['cod_amount'] as num?)?.toDouble() ??
          0,
      plannedDate: json['planned_date']?.toString(),
      note: json['note']?.toString(),
    );
  }
}

class DeliveryRepository {
  DeliveryRepository._();

  static final DeliveryRepository instance = DeliveryRepository._();

  Future<List<DeliveryOrderItem>> fetchDeliveryOrders({
    String? status,
    String? search,
  }) async {
    final res = await ApiClient.instance.dio.get(
      '/delivery-orders',
      queryParameters: {
        if (status != null && status.isNotEmpty && status != 'all') 'status': status,
        if (search != null && search.trim().isNotEmpty) 'search': search.trim(),
        'limit': 100,
      },
    );
    final data = res.data;
    if (data is List) {
      return data
          .whereType<Map<String, dynamic>>()
          .map(DeliveryOrderItem.fromJson)
          .toList();
    }
    return const [];
  }

  Future<DeliveryOrderItem> updateStatus({
    required int id,
    required String status,
    String? failReason,
    String? note,
  }) async {
    final res = await ApiClient.instance.dio.patch(
      '/delivery-orders/$id/status',
      data: {
        'status': status,
        if (failReason != null && failReason.trim().isNotEmpty)
          'fail_reason': failReason.trim(),
        if (note != null && note.trim().isNotEmpty) 'note': note.trim(),
      },
    );
    return DeliveryOrderItem.fromJson(res.data as Map<String, dynamic>);
  }
}
