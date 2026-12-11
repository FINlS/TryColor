import 'package:colorreality/app/color_reality_app.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  testWidgets('shows the app name and digital-preview disclaimer', (
    tester,
  ) async {
    await tester.pumpWidget(const ColorRealityApp());

    expect(find.text('ColorReality'), findsOneWidget);
    expect(
      find.text('Digital paint preview. Not a paint measurement.'),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });
}
