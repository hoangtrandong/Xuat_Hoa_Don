import 'package:flutter/material.dart';

import '../core/auth_service.dart';
import '../core/delivery_repository.dart';

class DeliveryScreen extends StatefulWidget {
  const DeliveryScreen({super.key});

  @override
  State<DeliveryScreen> createState() => _DeliveryScreenState();
}

class _DeliveryScreenState extends State<DeliveryScreen> {
  String _filter = 'all';
  bool _loading = false;
  String? _error;
  List<DeliveryOrderItem> _items = const [];

  static const List<DeliveryOrderItem> _demoItems = [
    DeliveryOrderItem(
      id: 1,
      code: 'GH-2026-001',
      customerName: 'Tạp hóa Minh Anh',
      customerAddress: '124 Nguyễn Trãi, Q.5',
      customerPhone: '0901234567',
      status: 'pending',
      totalAmount: 2450000,
    ),
    DeliveryOrderItem(
      id: 2,
      code: 'GH-2026-002',
      customerName: 'Siêu thị Mini Hòa Phát',
      customerAddress: '88 Lý Thường Kiệt, Q.10',
      customerPhone: '0912345678',
      status: 'in_transit',
      totalAmount: 5120000,
    ),
    DeliveryOrderItem(
      id: 3,
      code: 'GH-2026-003',
      customerName: 'Cửa hàng Thanh Tâm',
      customerAddress: '15 Lê Văn Sỹ, Q.3',
      customerPhone: '0987654321',
      status: 'delivered',
      totalAmount: 0,
    ),
  ];

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    if (AuthService.instance.isDemoMode) {
      setState(() {
        _items = _demoItems;
        _error = null;
      });
      return;
    }

    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final list = await DeliveryRepository.instance.fetchDeliveryOrders(
        status: _filter == 'all' ? null : _filter,
      );
      if (!mounted) return;
      setState(() => _items = list);
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = AuthService.formatDioError(e));
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _openActionSheet(DeliveryOrderItem item) async {
    final noteCtrl = TextEditingController(text: item.note ?? '');
    final action = await showModalBottomSheet<String>(
      context: context,
      isScrollControlled: true,
      builder: (ctx) => Padding(
        padding: EdgeInsets.fromLTRB(
          16,
          16,
          16,
          MediaQuery.of(ctx).viewInsets.bottom + 20,
        ),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              '${item.code} — ${item.customerName}',
              style: const TextStyle(fontSize: 16, fontWeight: FontWeight.bold),
            ),
            if (item.customerAddress.isNotEmpty) ...[
              const SizedBox(height: 4),
              Text(item.customerAddress, style: const TextStyle(color: Colors.black54)),
            ],
            const SizedBox(height: 12),
            TextField(
              controller: noteCtrl,
              decoration: const InputDecoration(
                labelText: 'Ghi chú / Lý do (nếu giao thất bại)',
                border: OutlineInputBorder(),
              ),
              maxLines: 2,
            ),
            const SizedBox(height: 14),
            FilledButton.icon(
              onPressed: () => Navigator.pop(ctx, 'delivered'),
              icon: const Icon(Icons.check_circle_outline),
              label: const Text('Xác nhận ĐÃ GIAO thành công'),
            ),
            const SizedBox(height: 8),
            OutlinedButton.icon(
              onPressed: () => Navigator.pop(ctx, 'in_transit'),
              icon: const Icon(Icons.local_shipping_outlined),
              label: const Text('Chuyển sang ĐANG GIAO'),
            ),
            const SizedBox(height: 8),
            TextButton.icon(
              onPressed: () => Navigator.pop(ctx, 'failed'),
              icon: const Icon(Icons.cancel_outlined, color: Colors.red),
              label: const Text(
                'Báo giao THẤT BẠI / Trả hàng',
                style: TextStyle(color: Colors.red),
              ),
            ),
          ],
        ),
      ),
    );

    final note = noteCtrl.text.trim();
    noteCtrl.dispose();
    if (action == null) return;

    if (AuthService.instance.isDemoMode) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('[Demo] Đã cập nhật ${item.code} → $action')),
      );
      return;
    }

    try {
      await DeliveryRepository.instance.updateStatus(
        id: item.id,
        status: action,
        failReason: action == 'failed' ? note : null,
        note: note,
      );
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Đã cập nhật phiếu ${item.code}')),
      );
      _load();
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(AuthService.formatDioError(e))),
      );
    }
  }

  @override
  Widget build(BuildContext context) {
    final visible = AuthService.instance.isDemoMode && _filter != 'all'
        ? _items.where((d) => d.status == _filter).toList()
        : _items;

    return Scaffold(
      appBar: AppBar(
        title: const Text('Phiếu giao hàng'),
        actions: [
          IconButton(
            tooltip: 'Tải lại',
            icon: const Icon(Icons.refresh),
            onPressed: _load,
          ),
        ],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(12, 8, 12, 4),
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(
                children: [
                  _buildChip('all', 'Tất cả'),
                  const SizedBox(width: 8),
                  _buildChip('pending', 'Chờ giao'),
                  const SizedBox(width: 8),
                  _buildChip('in_transit', 'Đang giao'),
                  const SizedBox(width: 8),
                  _buildChip('delivered', 'Đã giao'),
                ],
              ),
            ),
          ),
          Expanded(
            child: _loading
                ? const Center(child: CircularProgressIndicator())
                : _error != null
                    ? Center(
                        child: Padding(
                          padding: const EdgeInsets.all(20),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: [
                              Text(_error!, textAlign: TextAlign.center),
                              const SizedBox(height: 12),
                              FilledButton(
                                onPressed: _load,
                                child: const Text('Thử lại'),
                              ),
                            ],
                          ),
                        ),
                      )
                    : RefreshIndicator(
                        onRefresh: _load,
                        child: visible.isEmpty
                            ? ListView(
                                children: const [
                                  SizedBox(height: 80),
                                  Center(child: Text('Không có phiếu giao hàng nào.')),
                                ],
                              )
                            : ListView.separated(
                                padding: const EdgeInsets.all(12),
                                itemCount: visible.length,
                                separatorBuilder: (_, index) => const SizedBox(height: 10),
                                itemBuilder: (context, index) {
                                  final item = visible[index];
                                  final statusLabel = switch (item.status) {
                                    'pending' || 'draft' => 'Chờ giao',
                                    'in_transit' || 'delivering' => 'Đang giao',
                                    'delivered' || 'completed' => 'Đã giao',
                                    'failed' || 'returned' => 'Thất bại',
                                    _ => item.status,
                                  };
                                  final statusColor = switch (item.status) {
                                    'pending' || 'draft' => Colors.orange,
                                    'in_transit' || 'delivering' => Colors.blue,
                                    'delivered' || 'completed' => Colors.green,
                                    'failed' || 'returned' => Colors.red,
                                    _ => Colors.grey,
                                  };
                                  return Card(
                                    child: ListTile(
                                      title: Row(
                                        children: [
                                          Expanded(
                                            child: Text(
                                              item.customerName,
                                              style: const TextStyle(fontWeight: FontWeight.bold),
                                            ),
                                          ),
                                          Container(
                                            padding: const EdgeInsets.symmetric(
                                              horizontal: 8,
                                              vertical: 3,
                                            ),
                                            decoration: BoxDecoration(
                                              color: statusColor.withValues(alpha: 0.12),
                                              borderRadius: BorderRadius.circular(12),
                                            ),
                                            child: Text(
                                              statusLabel,
                                              style: TextStyle(
                                                fontSize: 11,
                                                fontWeight: FontWeight.w600,
                                                color: statusColor,
                                              ),
                                            ),
                                          ),
                                        ],
                                      ),
                                      subtitle: Padding(
                                        padding: const EdgeInsets.only(top: 4),
                                        child: Column(
                                          crossAxisAlignment: CrossAxisAlignment.start,
                                          children: [
                                            Text('${item.code} • ${item.customerAddress}'),
                                            const SizedBox(height: 2),
                                            Text(
                                              'Thu hộ COD: ${item.totalAmount.toStringAsFixed(0)} đ',
                                              style: const TextStyle(fontWeight: FontWeight.w600),
                                            ),
                                          ],
                                        ),
                                      ),
                                      trailing: const Icon(Icons.chevron_right),
                                      onTap: () => _openActionSheet(item),
                                    ),
                                  );
                                },
                              ),
                      ),
          ),
        ],
      ),
    );
  }

  Widget _buildChip(String value, String label) {
    return ChoiceChip(
      label: Text(label),
      selected: _filter == value,
      onSelected: (_) {
        setState(() => _filter = value);
        _load();
      },
    );
  }
}
