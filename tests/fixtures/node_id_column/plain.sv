// No macro and no conditional: columns count characters, not bytes, and not
// the parentheses the parser puts around the call of a size cast.
module plain(input logic a, b);
  wire p; wire p; wire p; wire p;
  /* µs */ wire q; wire q; wire q;
  wire [7:0] c = $clog2(8)'(1); wire r; wire r; wire r;
  assign p = a; assign q = b; assign r = a; assign c = b;
endmodule
