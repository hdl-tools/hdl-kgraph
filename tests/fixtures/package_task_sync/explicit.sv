// #284: an explicit import at file scope; the call binds formals by name.
import sync_pkg::sync2;
module pt_explicit(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync2(.s2(s2), .d(a_q), .s1(s1));
    q <= s2;
  end
endmodule
