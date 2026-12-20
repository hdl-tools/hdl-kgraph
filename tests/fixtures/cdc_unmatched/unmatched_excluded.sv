// #254: the only declarations of `scan_mod` and `clk_z`, in a file the
// build excludes: a name that matches only there still matches no net.
module um_excluded (input logic clk_z, input logic scan_mod, output logic q);
  always_ff @(posedge clk_z) q <= scan_mod;
endmodule
