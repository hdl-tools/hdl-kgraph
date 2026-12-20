// #284: a package declared in the caller's own file, called as pkg::t().
package local_sync_pkg;
  task automatic sync2(input logic d, ref logic s1, ref logic s2);
    s2 = s1; s1 = d;
  endtask
endpackage

module pt_same_file(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    local_sync_pkg::sync2(a_q, s1, s2);
    q <= s2;
  end
endmodule
