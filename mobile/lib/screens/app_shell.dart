import 'package:flutter/material.dart';

import '../core/api_client.dart';
import '../core/auth_service.dart';
import 'delivery_screen.dart';
import 'orders_screen.dart';
import 'route_screen.dart';
import 'sync_screen.dart';

class AppShell extends StatefulWidget {
  const AppShell({super.key});

  @override
  State<AppShell> createState() => _AppShellState();
}

class _AppShellState extends State<AppShell> {
  int _index = 0;

  @override
  Widget build(BuildContext context) {
    return ListenableBuilder(
      listenable: AuthService.instance,
      builder: (context, _) {
        final mode = AuthService.instance.workMode;
        final isSales = mode == AppWorkMode.sales;

        final screens = isSales
            ? const [
                RouteScreen(),
                OrdersScreen(),
                SyncScreen(),
                _AccountScreen(),
              ]
            : const [
                DeliveryScreen(),
                SyncScreen(),
                _AccountScreen(),
              ];

        final destinations = isSales
            ? const [
                NavigationDestination(
                  icon: Icon(Icons.route_outlined),
                  selectedIcon: Icon(Icons.route),
                  label: 'Tuyến',
                ),
                NavigationDestination(
                  icon: Icon(Icons.receipt_long_outlined),
                  selectedIcon: Icon(Icons.receipt_long),
                  label: 'Đơn hàng',
                ),
                NavigationDestination(
                  icon: Icon(Icons.cloud_sync_outlined),
                  selectedIcon: Icon(Icons.cloud_sync),
                  label: 'Đồng bộ',
                ),
                NavigationDestination(
                  icon: Icon(Icons.person_outline),
                  selectedIcon: Icon(Icons.person),
                  label: 'Tài khoản',
                ),
              ]
            : const [
                NavigationDestination(
                  icon: Icon(Icons.local_shipping_outlined),
                  selectedIcon: Icon(Icons.local_shipping),
                  label: 'Giao hàng',
                ),
                NavigationDestination(
                  icon: Icon(Icons.cloud_sync_outlined),
                  selectedIcon: Icon(Icons.cloud_sync),
                  label: 'Đồng bộ',
                ),
                NavigationDestination(
                  icon: Icon(Icons.person_outline),
                  selectedIcon: Icon(Icons.person),
                  label: 'Tài khoản',
                ),
              ];

        final safeIndex = _index >= screens.length ? 0 : _index;

        return Scaffold(
          body: IndexedStack(
            index: safeIndex,
            children: screens,
          ),
          bottomNavigationBar: NavigationBar(
            selectedIndex: safeIndex,
            onDestinationSelected: (i) => setState(() => _index = i),
            destinations: destinations,
          ),
        );
      },
    );
  }
}

class _AccountScreen extends StatelessWidget {
  const _AccountScreen();

  @override
  Widget build(BuildContext context) {
    final auth = AuthService.instance;
    final user = auth.currentUser;
    final mode = auth.workMode;
    final canSwitch = (user?.canUseSales ?? true) && (user?.canUseDelivery ?? true);

    return Scaffold(
      appBar: AppBar(title: const Text('Tài khoản & Chế độ làm việc')),
      body: ListView(
        padding: const EdgeInsets.all(16),
        children: [
          Card(
            child: ListTile(
              leading: const CircleAvatar(child: Icon(Icons.person)),
              title: Text(
                user?.fullName ?? 'Nhân viên',
                style: const TextStyle(fontWeight: FontWeight.bold),
              ),
              subtitle: Text(
                [
                  if (user?.employeeCode != null) 'Mã NV: ${user!.employeeCode}',
                  if (user?.distributorName != null) user!.distributorName!,
                  if (auth.isDemoMode) 'Chế độ Demo Offline',
                ].join(' • '),
              ),
            ),
          ),
          const SizedBox(height: 16),
          if (canSwitch) ...[
            const Text(
              'Chế độ làm việc',
              style: TextStyle(fontWeight: FontWeight.bold, fontSize: 14),
            ),
            const SizedBox(height: 8),
            SegmentedButton<AppWorkMode>(
              segments: const [
                ButtonSegment(
                  value: AppWorkMode.sales,
                  label: Text('Bán hàng (Sales)'),
                  icon: Icon(Icons.storefront_outlined),
                ),
                ButtonSegment(
                  value: AppWorkMode.delivery,
                  label: Text('Giao hàng (Shipper)'),
                  icon: Icon(Icons.local_shipping_outlined),
                ),
              ],
              selected: {mode},
              onSelectionChanged: (selected) {
                auth.setWorkMode(selected.first);
              },
            ),
            const SizedBox(height: 20),
          ],
          ListTile(
            leading: const Icon(Icons.dns_outlined),
            title: const Text('Máy chủ API'),
            subtitle: Text(ApiClient.instance.baseUrl),
          ),
          const Divider(),
          ListTile(
            leading: const Icon(Icons.logout, color: Colors.red),
            title: const Text('Đăng xuất', style: TextStyle(color: Colors.red)),
            onTap: () => auth.logout(),
          ),
        ],
      ),
    );
  }
}
