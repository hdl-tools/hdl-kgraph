module es(input logic ck, d, output logic q);
  always_ff @(posedge ck) q <= d;
endmodule
