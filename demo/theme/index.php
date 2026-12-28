<?php
/**
 * Lists: news, categories, search.
 *
 * @package Halfmoon
 */

get_header();
?>
<h1><?php echo esc_html( is_search() ? 'Search' : ( is_archive() ? wp_strip_all_tags( get_the_archive_title() ) : 'News' ) ); ?></h1>
<?php while ( have_posts() ) : ?>
	<?php the_post(); ?>
	<article class="card">
		<h2><a href="<?php the_permalink(); ?>"><?php the_title(); ?></a></h2>
		<?php the_excerpt(); ?>
	</article>
<?php endwhile; ?>
<?php
get_footer();
