module b(input logic a, output logic y);
`ifdef USE_LEAF
  leaf u (.a(a), .y(y));
`else
  assign y = a;
`endif
endmodule
