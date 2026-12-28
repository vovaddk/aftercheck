<?php
/**
 * Plugin Name: Halfmoon Orders
 * Description: Order form and basket of an imaginary bakery. Test material for aftercheck.
 * Version: 1.0.0
 * Requires at least: 6.5
 * Requires PHP: 8.0
 * License: MIT
 * Update URI: https://updates.halfmoon.invalid/halfmoon-orders
 *
 * @package Halfmoon
 */

defined( 'ABSPATH' ) || exit;

const HALFMOON_ORDERS_VERSION = '1.0.0';

const HALFMOON_PRODUCTS = array(
	'rye'       => array( 'Rye loaf', 4.5 ),
	'croissant' => array( 'Butter croissant', 2.2 ),
	'bun'       => array( 'Cardamom bun', 2.8 ),
);

add_action(
	'init',
	static function () {
		register_post_type(
			'halfmoon_order',
			array(
				'public' => false,
				'label'  => 'Orders',
			)
		);
	}
);

add_action(
	'wp_enqueue_scripts',
	static function () {
		$url = plugins_url( 'assets/', __FILE__ );
		wp_enqueue_style( 'halfmoon-orders', $url . 'orders.css', array(), HALFMOON_ORDERS_VERSION );
		wp_enqueue_script( 'halfmoon-orders', $url . 'orders.js', array(), HALFMOON_ORDERS_VERSION, true );
		wp_add_inline_script(
			'halfmoon-orders',
			'window.halfmoonOrders = ' . wp_json_encode( array( 'ajax' => admin_url( 'admin-ajax.php', 'relative' ) ) ) . ';',
			'before'
		);
	}
);

/**
 * Save a posted order.
 *
 * @return bool|null True or false after a submission, null when nothing was sent.
 */
function halfmoon_handle_order(): ?bool {
	if ( ! isset( $_POST['halfmoon_nonce'] ) ) {
		return null;
	}
	if ( ! wp_verify_nonce( sanitize_text_field( wp_unslash( $_POST['halfmoon_nonce'] ) ), 'halfmoon_order' ) ) {
		return false;
	}
	$name = sanitize_text_field( wp_unslash( $_POST['customer'] ?? '' ) );
	$id   = wp_insert_post(
		array(
			'post_type'    => 'halfmoon_order',
			'post_status'  => 'private',
			'post_title'   => $name,
			'post_content' => sanitize_textarea_field( wp_unslash( $_POST['message'] ?? '' ) ),
		)
	);
	return $id > 0;
}

add_shortcode(
	'halfmoon_order_form',
	static function (): string {
		$sent = halfmoon_handle_order();
		ob_start();
		?>
		<section class="halfmoon-order">
			<h2>Order for pickup</h2>
			<?php if ( true === $sent ) : ?>
				<p class="halfmoon-notice" role="status">Thank you, we have your order.</p>
			<?php elseif ( false === $sent ) : ?>
				<p class="halfmoon-notice" role="alert">Please try again.</p>
			<?php endif; ?>
			<form class="halfmoon-form" method="post" action="<?php echo esc_url( get_permalink() ); ?>">
				<?php wp_nonce_field( 'halfmoon_order', 'halfmoon_nonce' ); ?>
				<label>Your name <input name="customer" type="text" required autocomplete="name"></label>
				<label>Phone <input name="phone" type="tel" autocomplete="tel"></label>
				<label>What would you like? <textarea name="message" rows="4" required></textarea></label>
				<button type="submit">Send order</button>
			</form>
		</section>
		<?php
		return (string) ob_get_clean();
	}
);

add_shortcode(
	'halfmoon_products',
	static function (): string {
		$html = '<ul class="halfmoon-products">';
		foreach ( HALFMOON_PRODUCTS as $key => list( $name, $price ) ) {
			$html .= sprintf(
				'<li><h3>%1$s</h3><p>%2$s €</p><button type="button" data-product="%3$s">Add to basket</button></li>',
				esc_html( $name ),
				esc_html( number_format( $price, 2 ) ),
				esc_attr( $key )
			);
		}
		return $html . '</ul>';
	}
);

add_action(
	'wp_footer',
	static function () {
		echo '<p class="halfmoon-basket" role="status">Basket: <span data-basket>0</span></p>';
	}
);

/**
 * Put a product into the basket. The basket lives in a cookie.
 */
function halfmoon_add_to_basket(): void {
	$product = sanitize_key( wp_unslash( $_POST['product'] ?? '' ) );
	if ( ! isset( HALFMOON_PRODUCTS[ $product ] ) ) {
		wp_send_json_error( null, 400 );
	}
	$count = 1 + (int) ( $_COOKIE['halfmoon_basket'] ?? 0 );
	setcookie( 'halfmoon_basket', (string) $count, array( 'path' => '/', 'httponly' => true, 'samesite' => 'Lax' ) );
	wp_send_json_success( array( 'count' => $count ) );
}
add_action( 'wp_ajax_halfmoon_add', 'halfmoon_add_to_basket' );
add_action( 'wp_ajax_nopriv_halfmoon_add', 'halfmoon_add_to_basket' );

add_action(
	'wp_head',
	static function () {
		if ( is_front_page() ) {
			$data = array(
				'@context' => 'https://schema.org',
				'@type'    => 'Bakery',
				'name'     => 'Halfmoon Bakery',
			);
			echo '<script type="application/ld+json">' . wp_json_encode( $data ) . "</script>\n";
		}
	}
);
