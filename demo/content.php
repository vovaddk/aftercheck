<?php
/**
 * Fill the demo site. Run through `wp eval-file`.
 *
 * @package Halfmoon
 */

$halfmoon_page = static function ( string $title, string $slug, string $content ): int {
	return (int) wp_insert_post(
		array(
			'post_type'    => 'page',
			'post_status'  => 'publish',
			'post_title'   => $title,
			'post_name'    => $slug,
			'post_content' => $content,
		)
	);
};

update_option( 'blogdescription', 'Bread, buns and soup in a small town' );
update_option( 'permalink_structure', '/%postname%/' );
wp_delete_post( 1, true );
wp_delete_post( 2, true );

$images = '';
for ( $i = 1; $i <= 6; $i++ ) {
	$image = imagecreatetruecolor( 480, 320 );
	imagefill( $image, 0, 0, (int) imagecolorallocate( $image, 90 + $i * 25, 70 + $i * 15, 60 ) );
	imagefilledellipse( $image, 240, 160, 60 + $i * 30, 160, (int) imagecolorallocate( $image, 250, 230, 190 ) );
	$upload = wp_upload_dir( '2026/01' );
	imagepng( $image, "{$upload['path']}/loaf-$i.png" );
	$images .= sprintf( '<img src="%s/loaf-%d.png" alt="Loaf %d" width="480" height="320" loading="lazy">', $upload['url'], $i, $i );
}

$text  = '<p>We bake twice a day in a wood oven that is older than the street it stands on.</p>';
$home  = $halfmoon_page( 'Bread baked at dawn', 'home', $text . '<h2>Today</h2>[halfmoon_products]' );
$about = $halfmoon_page( 'About us', 'about', $text . '<h2>Our flour</h2><p>Three farms, all within an hour by bike.</p>' );
$news  = $halfmoon_page( 'News', 'news', '' );
$pages = array(
	'Home'    => $home,
	'About'   => $about,
	'Gallery' => $halfmoon_page( 'Gallery', 'gallery', "$text<div class=\"gallery\">$images</div>" ),
	'News'    => $news,
	'Contact' => $halfmoon_page( 'Contact', 'contact', '<p>Mill Lane 12, next to the bridge.</p>[halfmoon_order_form]' ),
);
update_option( 'show_on_front', 'page' );
update_option( 'page_on_front', $home );
update_option( 'page_for_posts', $news );

$category = wp_insert_term( 'Recipes', 'category' );
foreach ( array( 'Rye starter in five days', 'Why we closed on Monday', 'Soup for cold hands', 'A new oven door', 'Cardamom, twice', 'Bread for two' ) as $n => $title ) {
	wp_insert_post(
		array(
			'post_status'   => 'publish',
			'post_title'    => $title,
			'post_content'  => "<p>$title. A short note from the bakery, number $n.</p>$text",
			'post_date'     => gmdate( 'Y-m-d H:i:s', strtotime( "2026-01-10 +$n days" ) ),
			'post_category' => $n % 2 ? array( $category['term_id'] ) : array( 1 ),
		)
	);
}

$menu = wp_create_nav_menu( 'Main' );
foreach ( $pages as $label => $id ) {
	wp_update_nav_menu_item(
		$menu,
		0,
		array(
			'menu-item-title'     => $label,
			'menu-item-object'    => 'page',
			'menu-item-object-id' => $id,
			'menu-item-type'      => 'post_type',
			'menu-item-status'    => 'publish',
		)
	);
}
set_theme_mod( 'nav_menu_locations', array( 'primary' => $menu ) );
flush_rewrite_rules();
